"""Exported-file DFM: measure the release zip itself, not the board it came from.

DRC judges the document; the fab receives the Gerbers. This reads only the Gerber/Excellon
(and optionally the BOM/CPL) and reports what the fab's CAM will see: drill sizes and via count,
min drawn trace per copper layer, min copper-to-copper gap between DISTINCT pieces, copper to
board edge and to NPTH, annular ring on the outer layers, silkscreen strokes under 6 mil, and
BOM/CPL reconciliation. Promoted 2026-10-09 from stratos2-comms-v2 (dfm_revA2.py), where it
was run on every release (A2, A3, A4) and found the outline-width and footprint-dot cases below.

usage: python fabdfm.py <Gerber zip> [<bom.csv> <cpl.csv> [<copper.json>]]
       (or --zip/--bom/--cpl/--copper)
With copper.json (the board's live-copper snapshot, mm, Gerber frame) every gap under 6 mil is labelled
with the net on each side, so same-net slivers are separated from real different-net clearances.
Copper pieces per layer are rendered with rf-classification/gbr2shp.py (polarity applied).
Clearance = distance between DISTINCT copper pieces on one layer, whatever their nets.
"""
import csv, hashlib, io, re, sys, zipfile, collections, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
sys.stdout.reconfigure(encoding='utf-8', errors='replace')
from gbr2shp import render
from shapely.geometry import Point, MultiPolygon
from shapely.strtree import STRtree

MIL = 0.0254
_argv = sys.argv[1:]
if any(a.startswith('--') for a in _argv):
    import argparse
    _ap = argparse.ArgumentParser(); [_ap.add_argument(k) for k in ('--zip', '--bom', '--cpl', '--copper')]
    _a = _ap.parse_args(_argv)
    sys.argv = [sys.argv[0], _a.zip] + ([_a.bom, _a.cpl] if _a.bom and _a.cpl else []) + ([_a.copper] if _a.copper else [])
if len(sys.argv) < 2: sys.exit(__doc__)
ZIP = sys.argv[1]
z = zipfile.ZipFile(ZIP)
def rd(suffix):
    for f in z.namelist():
        if f.endswith(suffix): return z.read(f).decode('utf-8', 'replace')
print('zip', pathlib.Path(ZIP).parent.name, hashlib.sha256(open(ZIP, 'rb').read()).hexdigest()[:16])

# ---- drills
drills = []
for f in z.namelist():
    if not f.upper().endswith('.DRL'): continue
    tools, cur = {}, None
    for l in z.read(f).decode().splitlines():
        l = l.strip()
        m = re.match(r'T(\d+)C([\d.]+)', l)
        if m: tools[m.group(1)] = float(m.group(2)); continue
        m = re.match(r'T(\d+)$', l)
        if m: cur = tools.get(m.group(1)); continue
        m = re.match(r'X(-?[\d.]+)Y(-?[\d.]+)', l)
        if m: drills.append((f, cur, float(m.group(1)), float(m.group(2))))
print('\n== drills')
for f in sorted({d[0] for d in drills}):
    c = collections.Counter(d[1] for d in drills if d[0] == f)
    print(f'  {f:28s}', ', '.join(f'{k:.3f} mm x{v}' for k, v in sorted(c.items())))
pth = [d for d in drills if 'NPTH' not in d[0].upper() and 'Via' not in d[0]]
vias = [d for d in drills if 'Via' in d[0]]
print('  smallest plated drill', min(d[1] for d in pth + vias), 'mm; vias', len(vias))

# ---- copper
# copper members in stack order: Top, Inner1..n, Bottom (EasyEDA names; any layer count)
LAYERS = sorted([f for f in z.namelist() if re.search(r'(TopLayer\.GTL|InnerLayer\d+\.G\d+|BottomLayer\.GBL)$', f)],
                key=lambda f: (0 if f.endswith('.GTL') else 2 if f.endswith('.GBL') else 1, f))
def min_draw_width(txt):
    aps = {int(m.group(1)): float(m.group(2)) for m in re.finditer(r'%ADD(\d+)C,([\d.]+)', txt)}
    cur, used = None, set()
    for w in re.findall(r'([^%*\n]+)\*', txt):
        m = re.match(r'(?:G54)?D(\d+)$', w.strip())
        if m and int(m.group(1)) >= 10: cur = int(m.group(1)); continue
        if w.strip().endswith('D01') and cur in aps: used.add(aps[cur])
    return min(used) if used else None

outline_txt = rd('BoardOutlineLayer.GKO')
outline = render(outline_txt)
ol_w = min_draw_width(outline_txt)   # the stroke actually drawn, not the smallest aperture defined
npth = [Point(d[2], d[3]).buffer(d[1] / 2, 32) for d in drills if 'NPTH' in d[0].upper()]

CU = None
if len(sys.argv) >= 5:
    import json, math
    from shapely.geometry import LineString, Polygon
    CU = json.load(open(sys.argv[4]))
# EasyEDA layer ids as the copper snapshot records them: Top 1, Bottom 2, Inner1.. = 15..
LID = {f: (1 if f.endswith('.GTL') else 2 if f.endswith('.GBL') else 14 + int(re.search(r'InnerLayer(\d+)', f).group(1))) for f in LAYERS}
def net_at(lid, x, y):
    """Net of the copper object at (x, y) on layer lid, from the snapshot; tracks/vias/pads before pours."""
    P = Point(x, y); hit = set()
    for v in CU['vias']:
        if math.hypot(v['x'] - x, v['y'] - y) <= v['r'] + 0.02: hit.add(v['net'])
    for q in CU['pads']:
        if (q['layer'] == lid or q['layer'] == 12) and abs(q['x'] - x) <= max(q['hx'], q['hy']) + 0.02 \
                and abs(q['y'] - y) <= max(q['hx'], q['hy']) + 0.02: hit.add(q['net'] or '(no net)')
    for g in CU['segs']:
        if g['layer'] == lid and LineString([g['a'], g['b']]).distance(P) <= g['hw'] + 0.02: hit.add(g['net'])
    if hit: return '/'.join(sorted(hit))
    for q in CU['pours']:
        if q['layer'] == lid and any(len(r) > 3 and Polygon(r).contains(P) for r in q['rings']): return q['net'] + '(pour)'
    return '?'

print('\n== copper (clearance between distinct pieces; JLC multilayer min 3.5 mil; house rule 8 mil)')
worst = []
for L in LAYERS:
    txt = rd(L)
    g = render(txt)
    parts = list(g.geoms) if isinstance(g, MultiPolygon) else [g]
    tree = STRtree(parts)
    pairs = {}
    for i, p in enumerate(parts):
        for j in tree.query(p.buffer(8 * MIL)):
            j = int(j)
            if j <= i: continue
            d = p.distance(parts[j])
            if d < 8 * MIL:
                pairs[(i, j)] = d
    ds = sorted(pairs.items(), key=lambda kv: kv[1])
    edge = min(p.distance(outline) for p in parts) + ol_w / 2
    hole = min(p.distance(h) for p in parts for h in npth) if npth else None
    n35 = sum(1 for _, d in ds if d < 3.5 * MIL); n6 = sum(1 for _, d in ds if d < 6 * MIL)
    print(f'  {L:26s} pieces {len(parts):5d}  min trace {min_draw_width(txt):.4f} mm  '
          f'min gap {ds[0][1] / MIL:.2f} mil  <3.5 mil {n35}  <6 mil {n6}  6-8 mil {len(ds) - n6}  '
          f'copper-edge {edge:.3f} mm  copper-NPTH {hole:.3f} mm')
    from shapely.ops import nearest_points
    for (i, j), d in ds:
        if d >= 6 * MIL: break
        a, b = nearest_points(parts[i], parts[j])
        na = nb = ''
        if CU:
            # step 20 um into each piece, away from the other, and read the net there
            dx, dy = b.x - a.x, b.y - a.y; n = math.hypot(dx, dy) or 1
            na = net_at(LID[L], a.x - 0.02 * dx / n, a.y - 0.02 * dy / n)
            nb = net_at(LID[L], b.x + 0.02 * dx / n, b.y + 0.02 * dy / n)
        worst.append((d / MIL, L, round((a.x + b.x) / 2, 2), round((a.y + b.y) / 2, 2), na, nb))
    if L.endswith('.GTL'): top = parts
    if L.endswith('.GBL'): bot = parts
same = [w for w in worst if w[4] and w[4] == w[5]]
diff = [w for w in worst if not (w[4] and w[4] == w[5])]
print(f'  gaps under 6 mil: {len(worst)}; same net both sides: {len(same)}; different or unresolved: {len(diff)}')
for d, l, x, y, na, nb in sorted(diff):
    print(f'    {d:5.2f} mil  {l.split("_")[1].split(".")[0]:11s} ({x:7.2f},{y:7.2f})  {na} | {nb}')
for d, l, x, y, na, nb in sorted(same)[:8]:
    print(f'    same-net {d:5.2f} mil  {l.split("_")[1].split(".")[0]:11s} ({x:7.2f},{y:7.2f})  {na}')

# ---- annular ring on the outer layers (copper around each plated hole)
print('\n== annular ring (outer layers)')
for name, parts in (('Top', top), ('Bottom', bot)):
    tree = STRtree(parts); rings = []
    for f, dia, x, y in pth + vias:
        pt = Point(x, y)
        hit = [parts[int(k)] for k in tree.query(pt) if parts[int(k)].contains(pt)]
        if not hit: rings.append((-1, f, x, y)); continue
        rings.append((hit[0].exterior.distance(pt) - dia / 2, f, x, y))
    bad = [r for r in rings if r[0] < 0]
    ok = sorted(r for r in rings if r[0] >= 0)
    print(f'  {name}: {len(rings)} holes, min ring {ok[0][0]:.3f} mm at ({ok[0][2]},{ok[0][3]}), holes without copper {len(bad)}')

# ---- silkscreen
for L in ('Gerber_TopSilkscreenLayer.GTO', 'Gerber_BottomSilkscreenLayer.GBO'):
    txt = rd(L)
    if txt is None: continue
    aps = {int(m.group(1)): float(m.group(2)) for m in re.finditer(r'%ADD(\d+)C,([\d.]+)', txt)}
    cnt = collections.Counter(); cur = None
    for w in re.findall(r'([^%*\n]+)\*', txt):
        m = re.match(r'(?:G54)?D(\d+)$', w.strip())
        if m and int(m.group(1)) >= 10: cur = int(m.group(1)); continue
        if w.strip().endswith('D01') and cur in aps: cnt[aps[cur]] += 1
    thin = sum(v for k, v in cnt.items() if k < 0.1524 - 1e-4)
    print(f'\n== {L}: {sum(cnt.values())} strokes, widths {dict(sorted(cnt.items()))}, below 6 mil: {thin}')

# ---- BOM / CPL
if len(sys.argv) >= 4:
    def rows(p):
        t = open(p, 'rb').read()
        s = t.decode('utf-16') if t[:2] in (bytes([0xff, 0xfe]), bytes([0xfe, 0xff])) else t.decode('utf-8-sig')
        return list(csv.reader(io.StringIO(s), delimiter='\t' if '\t' in s.splitlines()[0] else ','))
    b, c = rows(sys.argv[2]), rows(sys.argv[3])
    bh, ch = b[0], c[0]
    di = next(i for i, h in enumerate(bh) if 'Designator' in h)
    li = next((i for i, h in enumerate(bh) if 'LCSC' in h or 'Supplier Part' in h), None)
    des_b = [d.strip() for r in b[1:] if len(r) > di for d in r[di].split(',') if d.strip()]
    ci = next(i for i, h in enumerate(ch) if 'Designator' in h)
    des_c = [r[ci].strip() for r in c[1:] if len(r) > ci and r[ci].strip()]
    miss = [r[di] for r in b[1:] if li is not None and len(r) > li and not r[li].strip()]
    print(f'\n== BOM/CPL: {len(b) - 1} lines / {len(des_b)} placements; CPL {len(des_c)}; '
          f'BOM-not-CPL {sorted(set(des_b) - set(des_c))}; CPL-not-BOM {sorted(set(des_c) - set(des_b))}; '
          f'lines without LCSC {len(miss)}; duplicate designators {len(des_b) - len(set(des_b))}')
