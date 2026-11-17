"""Geometric diff of two Gerber/Excellon zips -- the "is this still the release?" gate.

Run it whenever a released board might have moved: after an EasyEDA hang or restart, before
uploading an order, and between two revisions to state exactly what changed. `edacheck`'s
"in sync" covers the schematic only; a pour dragged 0.2 mm or a via that crept off its pad
shows up nowhere but here (skill-observations 93, 94).

Two levels:
  1. PRIMITIVES: every flash / draw / region keyed by aperture SHAPE (not D-code, which
     renumbers between exports) + coordinates. Identical = the files describe the same
     drawing.
  2. COPPER (--xor, default on): for each layer whose primitives differ, both layers are
     rendered (gbr2shp) and the symmetric difference measured in mm^2. EasyEDA re-serialises
     a pour region with a different vertex sequence for the SAME copper, so a primitive
     difference alone is not a change; an XOR of 0.000000 mm^2 settles it (verified
     2026-10-07: Inner2 "-1 +1" region, XOR 0).

usage:
  python gbrdiff.py OLD.zip NEW.zip                 # report; exit 0 = same copper/drills
  python gbrdiff.py OLD.zip NEW.zip --window x0,y0,x1,y1   # only report changes inside (mm)
  python gbrdiff.py OLD.zip NEW.zip --show 12 --no-xor

Exit code: 0 when every layer is identical or its XOR is below --tol mm^2 and every drill
file is identical; 1 otherwise. So it can gate a script.
"""
import argparse, os, re, sys, zipfile
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def parse_gerber(txt):
    aps, prims = {}, Counter()
    fs_dec = 4; unit = 1.0
    cur = None; x = y = 0; region = None; interp = 'G01'
    for blk in re.finditer(r'%([^%]*)%|([^%*]*)\*', txt, re.S):
        ext, word = blk.group(1), blk.group(2)
        if ext is not None:
            for st in [s for s in ext.split('*') if s.strip()]:
                st = st.strip()
                m = re.match(r'FSLAX(\d)(\d)Y', st)
                if m: fs_dec = int(m.group(2))
                if st.startswith('MOIN'): unit = 25.4
                if st.startswith('MOMM'): unit = 1.0
                m = re.match(r'ADD(\d+)([A-Za-z_][\w.]*),?(.*)', st)
                if m:
                    aps[int(m.group(1))] = (m.group(2), m.group(3))
            continue
        w = (word or '').strip()
        if not w: continue
        m = re.match(r'(?:G54)?D(\d+)$', w)
        if m and int(m.group(1)) >= 10:
            cur = aps.get(int(m.group(1))); continue
        if w.startswith('G36'): region = []; continue
        if w.startswith('G37'):
            if region: prims[('REGION', tuple(region))] += 1
            region = None; continue
        for g in ('G01', 'G02', 'G03'):
            if w.startswith(g): interp = g; w = w[3:]
        m = re.match(r'(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0?([123])$', w)
        if not m: continue
        nx = round(int(m.group(1)) / 10**fs_dec * unit, 4) if m.group(1) else x
        ny = round(int(m.group(2)) / 10**fs_dec * unit, 4) if m.group(2) else y
        d = m.group(5)
        if region is not None:
            region.append((interp, nx, ny))
        elif d == '1':
            a, b = sorted([(x, y), (nx, ny)])
            prims[('DRAW', cur, interp, a, b)] += 1
        elif d == '3':
            prims[('FLASH', cur, nx, ny)] += 1
        x, y = nx, ny
    return prims


def parse_drill(txt):
    tools, hits, cur = {}, Counter(), None
    unit = 1.0
    for l in txt.splitlines():
        l = l.strip()
        if l.startswith('INCH'): unit = 25.4
        m = re.match(r'T(\d+)C([\d.]+)', l)
        if m: tools[m.group(1)] = float(m.group(2)) * unit; continue
        m = re.match(r'T(\d+)$', l)
        if m: cur = tools.get(m.group(1)); continue
        m = re.match(r'X(-?[\d.]+)Y(-?[\d.]+)', l)
        if m: hits[(cur, round(float(m.group(1)) * unit, 4), round(float(m.group(2)) * unit, 4))] += 1
    return hits


def load(zp):
    """{member name: (kind, Counter of primitives, raw text)} for every Gerber/drill member."""
    z = zipfile.ZipFile(zp); out = {}
    for f in z.namelist():
        t = z.read(f).decode('utf-8', 'replace')
        if f.upper().endswith('.DRL'): out[f] = ('drill', parse_drill(t), t)
        elif re.search(r'\.G\w+$', f, re.I): out[f] = ('gerber', parse_gerber(t), t)
    return out


def _coords(k):
    """Every (x, y) a primitive key mentions, for --window filtering."""
    pts = []
    def walk(v):
        if isinstance(v, tuple):
            if len(v) == 2 and all(isinstance(c, float) for c in v): pts.append(v); return
            if len(v) == 3 and isinstance(v[0], str) and all(isinstance(c, float) for c in v[1:]):
                pts.append(v[1:]); return
            for e in v: walk(e)
        elif isinstance(v, float):
            pass
    walk(k)
    # drill keys are (dia, x, y)
    if not pts and isinstance(k, tuple) and len(k) == 3 and all(isinstance(c, float) for c in k[1:]):
        pts.append(k[1:])
    return pts


def compare(a_zip, b_zip, window=None, show=6, xor=True, tol=1e-4, out=print):
    """Print the per-member report; return True when the two zips are the same board."""
    A, B = load(a_zip), load(b_zip)
    same = True
    for f in sorted(set(A) | set(B)):
        if f not in A or f not in B:
            out(f'{f:36s} ONLY IN {"NEW" if f in B else "OLD"}'); same = False; continue
        kind, a, ta = A[f]; _, b, tb = B[f]
        rem, add = a - b, b - a
        if window:
            x0, y0, x1, y1 = window
            inside = lambda k: any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in _coords(k))
            rem = Counter({k: n for k, n in rem.items() if inside(k)})
            add = Counter({k: n for k, n in add.items() if inside(k)})
        if not rem and not add:
            out(f'{f:36s} geometry identical ({sum(a.values())} primitives)'); continue
        line = f'{f:36s} -{sum(rem.values())} +{sum(add.values())} of {sum(a.values())}->{sum(b.values())}'
        if kind == 'gerber' and xor and not window:
            from gbr2shp import render
            ga, gb = render(ta), render(tb)
            if ga is None or gb is None:
                d = None
            else:
                d = ga.symmetric_difference(gb)
            area = 0.0 if d is None or d.is_empty else d.area
            if area < tol:
                out(f'{line}  -> COPPER IDENTICAL (XOR {area:.6f} mm2; re-serialised, not changed)')
                continue
            bx = [round(v, 2) for v in d.bounds]
            out(f'{line}  -> XOR {area:.4f} mm2 within {bx}')
        else:
            out(line)
        same = False
        for tag, c in (('-', rem), ('+', add)):
            for k, n in list(c.items())[:show]:
                out(f'    {tag} {n}x {str(k)[:220]}')
    return same


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('old'); ap.add_argument('new')
    ap.add_argument('--window', help='x0,y0,x1,y1 mm: report only changes touching this box')
    ap.add_argument('--show', type=int, default=6, help='primitives listed per side per layer')
    ap.add_argument('--no-xor', action='store_true', help='skip the copper XOR measurement')
    ap.add_argument('--tol', type=float, default=1e-4, help='XOR area (mm2) treated as identical')
    a = ap.parse_args()
    win = tuple(float(v) for v in a.window.split(',')) if a.window else None
    same = compare(a.old, a.new, win, a.show, not a.no_xor, a.tol)
    print('\nVERDICT:', 'SAME BOARD (geometry and drills)' if same else 'DIFFERENT -- read the rows above')
    sys.exit(0 if same else 1)


if __name__ == '__main__':
    main()
