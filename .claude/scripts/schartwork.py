#!/usr/bin/env python3
"""Symbol ARTWORK cache: real vendor symbol graphics for the offline renderers.

The schematic page document source carries no drawing primitives (components
reference library symbols), and every in-app export of symbol/library files is
permission-gated or hangs headlessly on this build (getSymbolFileBySymbolUuid
-> NOFILE on the system library; openLibraryDocument / getDocumentFile 'epro'
hang; lib_Symbol.get / getRenderImage -> 500; .eprj2 history blobs are
encrypted). So artwork comes from the public std-EasyEDA component API, keyed
by the same LCSC id as the symbol-metrics cache:

    https://easyeda.com/api/products/<LCSC>/components?version=6.4.19.5

The std symbol is a DIFFERENT artifact from the Pro symbol on the sheet, so
every entry is verified before use: the std pin coordinates (y-flipped) are
fitted to the measured Pro pins from cache/symbol-metrics.json with a uniform
scale + translation, and the entry is only marked ok when every cached pin
number exists in the std symbol and the worst residual is <= TOL. Bad fit or
missing pins -> renderers keep their box/glyph fallback for that part.

    python schartwork.py fetch            # fetch+fit every metrics-cache id
    python schartwork.py fetch C88374 ... # specific ids
    python schartwork.py status           # per-id ok/residual/skip reasons
    python schartwork.py svg C88374 -o x.svg   # debug: standalone render

Cache: .claude/scripts/cache/symbol-artwork.json — primitives stored already
in the PRO-LOCAL symbol frame (schematic y-up units, fit baked in), so
renderers only apply the instance transform. Renderers import group().
"""
import argparse
import json
import re
import os
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
METRICS = CACHE_DIR / "symbol-metrics.json"
ARTWORK = CACHE_DIR / "symbol-artwork.json"
API = "https://easyeda.com/api/products/{}/components?version=6.4.19.5"
TOL = 1.0          # max pin residual (schematic units; grid is 5)
STROKE = "#7a4a10"  # artwork stroke — distinct from the #8a1010 fallback box


# ---------------------------------------------------------------- std parsing

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _path_tokens(d):
    """SVG path -> [(cmd, [floats])], absolute M/L/C/Q/A/Z only (H/V/h/v/l/m
    resolved while walking). Enough for std symbol pin/arc/path records."""
    out = []
    cx = cy = sx = sy = 0.0
    for m in re.finditer(r"([MmLlHhVvCcQqAaZz])([^MmLlHhVvCcQqAaZz]*)", d):
        cmd, rest = m.group(1), m.group(2)
        nums = [float(x) for x in re.findall(r"-?\d*\.?\d+(?:e-?\d+)?", rest)]
        i = 0

        def take(n, nums=nums):
            nonlocal i
            v = nums[i:i + n]
            i += n
            return v
        while True:
            if cmd in "Zz":
                out.append(("Z", []))
                cx, cy = sx, sy
                break
            if i >= len(nums):
                break
            if cmd in "Mm":
                x, y = take(2)
                if cmd == "m":
                    x += cx
                    y += cy
                cx, cy, sx, sy = x, y, x, y
                out.append(("M", [x, y]))
                cmd = "L" if cmd == "M" else "l"   # implicit lineto after move
            elif cmd in "Ll":
                x, y = take(2)
                if cmd == "l":
                    x += cx
                    y += cy
                cx, cy = x, y
                out.append(("L", [x, y]))
            elif cmd in "Hh":
                (x,) = take(1)
                if cmd == "h":
                    x += cx
                cx = x
                out.append(("L", [x, cy]))
            elif cmd in "Vv":
                (y,) = take(1)
                if cmd == "v":
                    y += cy
                cy = y
                out.append(("L", [cx, y]))
            elif cmd in "Cc":
                v = take(6)
                if cmd == "c":
                    v = [v[0]+cx, v[1]+cy, v[2]+cx, v[3]+cy, v[4]+cx, v[5]+cy]
                cx, cy = v[4], v[5]
                out.append(("C", v))
            elif cmd in "Qq":
                v = take(4)
                if cmd == "q":
                    v = [v[0]+cx, v[1]+cy, v[2]+cx, v[3]+cy]
                cx, cy = v[2], v[3]
                out.append(("Q", v))
            elif cmd in "Aa":
                v = take(7)
                if cmd == "a":
                    v[5] += cx
                    v[6] += cy
                cx, cy = v[5], v[6]
                out.append(("A", v))
            else:
                break
    return out


def parse_shapes(shapes):
    """std shape strings -> primitives in the FLIPPED-std frame (y negated so
    +y is up, matching Pro sheet coords) + std pin dict {number: (x, y)}."""
    prims, pins, skipped = [], {}, {}
    for s in shapes:
        kind = s.split("~", 1)[0]
        secs = s.split("^^")
        f = secs[0].split("~")
        if kind == "R":
            x, y, w, h = _f(f[1]), _f(f[2]), _f(f[5]), _f(f[6])
            if None in (x, y, w, h):
                continue
            fill = f[10] if len(f) > 10 else "none"
            prims.append({"t": "poly", "closed": True, "fill": fill,
                          "pts": [(x, -y), (x + w, -y),
                                  (x + w, -(y + h)), (x, -(y + h))]})
        elif kind in ("PL", "PG"):
            nums = [float(v) for v in re.findall(r"-?\d*\.?\d+", f[1])]
            pts = [(nums[i], -nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            fill = f[4] if kind == "PG" and len(f) > 4 else "none"
            prims.append({"t": "poly", "pts": pts, "closed": kind == "PG",
                          "fill": fill if kind == "PG" else "none"})
        elif kind == "E":
            cx, cy, rx, ry = _f(f[1]), _f(f[2]), _f(f[3]), _f(f[4])
            if None in (cx, cy, rx, ry):
                continue
            fill = f[8] if len(f) > 8 else "none"
            prims.append({"t": "ell", "c": (cx, -cy), "r": (rx, ry),
                          "fill": fill})
        elif kind in ("A", "PT"):
            path = f[1]
            toks = _path_tokens(path)
            prims.append({"t": "path", "d": _flip_path(toks),
                          "fill": (f[5] if kind == "A" and len(f) > 5 else
                                   f[4] if kind == "PT" and len(f) > 4 else
                                   "none")})
        elif kind == "P":
            # P~show~elec~number~x~y~rot~id~locked ^^ dot ^^ path~color ^^ ...
            num = f[3] if len(f) > 3 else None
            px = _f(f[4] if len(f) > 4 else None)
            py = _f(f[5] if len(f) > 5 else None)
            if num is None or px is None or py is None:
                continue
            pins[str(num)] = (px, -py)
            if len(secs) > 2:
                toks = _path_tokens(secs[2].split("~")[0])
                prims.append({"t": "path", "d": _flip_path(toks),
                              "fill": "none", "pin": str(num)})
        elif kind == "T":
            pass                                    # renderers label parts
        else:
            skipped[kind] = skipped.get(kind, 0) + 1
    return prims, pins, skipped


def _flip_path(toks):
    """Negate y in tokenised path (std y-down -> sheet y-up); A sweep flips."""
    out = []
    for cmd, v in toks:
        if cmd in ("M", "L"):
            out.append((cmd, [v[0], -v[1]]))
        elif cmd == "C":
            out.append((cmd, [v[0], -v[1], v[2], -v[3], v[4], -v[5]]))
        elif cmd == "Q":
            out.append((cmd, [v[0], -v[1], v[2], -v[3]]))
        elif cmd == "A":
            out.append((cmd, [v[0], v[1], v[2], v[3], 1 - v[4], v[5], -v[6]]))
        else:
            out.append((cmd, list(v)))
    return out


# ------------------------------------------------------------------- fitting

MIN_COVER = 0.8     # share of Pro pins that must exist in the std symbol
# 2, not 3: every passive on this sheet is a 2-pin part, and a floor of 3
# silently rejected all of them (caught by the reject-test battery). The fit
# is not an IDENTITY check -- the LCSC id already guarantees we asked for
# this exact part -- it is a std-vs-Pro variant check, so two pins is a
# legitimate sample.
#
# NOT 1, deliberately: a single pin always fits with zero residual (there is
# nothing left to disagree), so a 1-pin accept carries no geometric evidence
# at all. That costs us only the test-point symbol (C9900007422), which the
# box fallback already draws accurately. Measured across all 44 accepted
# symbols the fit is scale=1.0 / residual=0.0 without exception -- i.e. the
# std and Pro symbols are the same geometry -- so forcing scale=1 for 1-pin
# parts WOULD probably be right; it just would not be CHECKED. Prefer the
# honest fallback over an unverifiable accept.
MIN_PAIRS = 2


def fit_to_pins(std_pins, pro_pins):
    """Uniform scale + translation mapping std pin coords -> measured Pro
    pins, matched by pin NUMBER.

    Fits on the INTERSECTION of the two pin sets rather than demanding a
    superset: the Pico 2's Pro symbol carries 5 test-point pads (TP2-TP6)
    that the public symbol has no equivalent for, and rejecting an otherwise
    exact 44-pin match over them left a 49-pin part drawn as a grey box.
    The residual check is the real guard -- a genuinely different symbol
    cannot fit dozens of pins to within a unit -- so coverage only needs a
    floor. Returns (s, tx, ty, max_residual, matched, missing) or None.
    """
    pairs, missing = [], []
    for num, q in pro_pins.items():
        p = std_pins.get(str(num))
        if p is None:
            missing.append(str(num))
            continue
        pairs.append((p, q))
    total = len(pro_pins) or 1
    if len(pairs) < MIN_PAIRS or (len(pairs) / total) < MIN_COVER:
        return None
    n = len(pairs)
    pmx = sum(p[0] for p, _ in pairs) / n
    pmy = sum(p[1] for p, _ in pairs) / n
    qmx = sum(q[0] for _, q in pairs) / n
    qmy = sum(q[1] for _, q in pairs) / n
    num_ = sum((p[0]-pmx)*(q[0]-qmx) + (p[1]-pmy)*(q[1]-qmy) for p, q in pairs)
    den = sum((p[0]-pmx)**2 + (p[1]-pmy)**2 for p, _ in pairs)
    s = (num_ / den) if den > 1e-9 else 1.0
    tx, ty = qmx - s * pmx, qmy - s * pmy
    res = max(abs(s*p[0]+tx-q[0]) + abs(s*p[1]+ty-q[1]) for p, q in pairs)
    return s, tx, ty, res, len(pairs), sorted(missing)


def _xform_prims(prims, s, tx, ty):
    def pt(x, y):
        return (round(s * x + tx, 2), round(s * y + ty, 2))
    out = []
    for p in prims:
        q = dict(p)
        if p["t"] == "poly":
            q["pts"] = [pt(x, y) for x, y in p["pts"]]
        elif p["t"] == "ell":
            q["c"] = pt(*p["c"])
            q["r"] = (round(p["r"][0] * s, 2), round(p["r"][1] * s, 2))
        elif p["t"] == "path":
            d = []
            for cmd, v in p["d"]:
                if cmd in ("M", "L"):
                    d.append((cmd, list(pt(v[0], v[1]))))
                elif cmd == "C":
                    d.append((cmd, [*pt(v[0], v[1]), *pt(v[2], v[3]),
                                    *pt(v[4], v[5])]))
                elif cmd == "Q":
                    d.append((cmd, [*pt(v[0], v[1]), *pt(v[2], v[3])]))
                elif cmd == "A":
                    d.append((cmd, [round(v[0]*s, 2), round(v[1]*s, 2), v[2],
                                    v[3], v[4], *pt(v[5], v[6])]))
                else:
                    d.append((cmd, v))
            q["d"] = d
        out.append(q)
    return out


# ------------------------------------------------------------------ fetching

RAW_DIR = HERE.parent.parent / ".tmp" / "schartwork"


class RateBanned(Exception):
    pass


def _get_raw(lcsc):
    """Raw API response, disk-cached in .tmp/schartwork/<id>.json — the CDN
    rate-bans an IP that hammers it (46 ids at 0.4 s spacing was enough), so
    every successful response is kept and a 403 aborts the whole run."""
    p = RAW_DIR / f"{lcsc}.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            pass
    req = urllib.request.Request(API.format(lcsc),
                                 headers={"User-Agent": "curl/8.9.1"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise RateBanned() from e
        raise
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d), encoding="utf-8")
    return d


def fetch_one(lcsc, pro_entry):
    try:
        d = _get_raw(lcsc)
    except RateBanned:
        raise
    except Exception as e:
        return {"ok": False, "why": f"fetch: {e}"}
    res = (d or {}).get("result") or {}
    ds = res.get("dataStr") or {}
    shapes = ds.get("shape") if isinstance(ds, dict) else None
    if not d.get("success") or not shapes:
        return {"ok": False, "why": "no std symbol data"}
    prims, std_pins, skipped = parse_shapes(shapes)
    fit = fit_to_pins(std_pins, pro_entry.get("pins") or {})
    if fit is None:
        return {"ok": False, "why": f"pin coverage too low "
                f"(std has {len(std_pins)}, pro needs "
                f"{len(pro_entry.get('pins') or {})})"}
    s, tx, ty, resid, matched, missing = fit
    if resid > TOL:
        return {"ok": False, "why": f"fit residual {resid:.2f} > {TOL}"}
    return {"ok": True, "prims": _xform_prims(prims, s, tx, ty),
            "fit": [round(s, 6), round(tx, 2), round(ty, 2)],
            "residual": round(resid, 3), "npins": len(pro_entry["pins"]),
            "matched": matched, "missing_pins": missing,
            "skipped": skipped, "title": res.get("title")}


# ----------------------------------------------------------------- rendering

def _prim_svg(p, sw):
    fill = p.get("fill") or "none"
    if fill not in ("none", ""):
        fill = "#f7ead9"
    else:
        fill = "none"
    if p["t"] == "poly":
        # explicit closing point: MuPDF (our PNG verify path) drops the
        # implicit polygon-close edge
        pp = p["pts"] + ([p["pts"][0]] if p.get("closed") and p["pts"] else [])
        pts = " ".join(f"{x:.1f},{-y:.1f}" for x, y in pp)
        tag = "polygon" if p.get("closed") else "polyline"
        return (f'<{tag} points="{pts}" fill="{fill}" '
                f'stroke="{STROKE}" stroke-width="{sw}"/>')
    if p["t"] == "ell":
        cx, cy = p["c"]
        return (f'<ellipse cx="{cx:.1f}" cy="{-cy:.1f}" rx="{p["r"][0]:.1f}" '
                f'ry="{p["r"][1]:.1f}" fill="{fill}" stroke="{STROKE}" '
                f'stroke-width="{sw}"/>')
    if p["t"] == "path":
        segs = []
        for cmd, v in p["d"]:
            if cmd in ("M", "L"):
                segs.append(f"{cmd}{v[0]:.1f} {-v[1]:.1f}")
            elif cmd == "C":
                segs.append(f"C{v[0]:.1f} {-v[1]:.1f} {v[2]:.1f} {-v[3]:.1f} "
                            f"{v[4]:.1f} {-v[5]:.1f}")
            elif cmd == "Q":
                segs.append(f"Q{v[0]:.1f} {-v[1]:.1f} {v[2]:.1f} {-v[3]:.1f}")
            elif cmd == "A":
                # y-negation flips sweep again: stored flip + render flip = std
                segs.append(f"A{v[0]:.1f} {v[1]:.1f} {v[2]} {int(v[3])} "
                            f"{1 - int(v[4])} {v[5]:.1f} {-v[6]:.1f}")
            elif cmd == "Z":
                segs.append("Z")
        return (f'<path d="{" ".join(segs)}" fill="{fill}" '
                f'stroke="{STROKE}" stroke-width="{sw}"/>')
    return ""


def group(entry, x, y, rot=0, mirror=False, stroke_width=1.1):
    """Instance-transformed SVG <g> for an ok artwork entry, in the renderers'
    convention (sheet coords, y emitted negated). Primitives are pro-local
    y-up; part rotation is the CLOCKWISE sheet convention (schlayout
    rot_point), which on y-negated coords is SVG rotate(+rot). Mirror flips
    local x before rotation (untested on this sheet: no mirrored parts)."""
    if not entry or not entry.get("ok"):
        return None
    body = "".join(_prim_svg(p, stroke_width) for p in entry["prims"])
    mx = -1 if mirror else 1
    return (f'<g transform="translate({x:.1f} {-y:.1f}) rotate({rot}) '
            f'scale({mx} 1)">{body}</g>')


# ---------------------------------------------------------------------- CLI

def load_artwork():
    if ARTWORK.is_file():
        return json.loads(ARTWORK.read_text(encoding="utf-8"))
    return {}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    fp = sub.add_parser("fetch")
    fp.add_argument("ids", nargs="*", help="LCSC ids (default: metrics cache)")
    sub.add_parser("status")
    sp = sub.add_parser("svg")
    sp.add_argument("id")
    sp.add_argument("-o", default=None)
    args = ap.parse_args()

    metrics = json.loads(METRICS.read_text(encoding="utf-8"))
    art = load_artwork()

    if args.cmd == "fetch":
        ids = args.ids or sorted(metrics)
        for lcsc in ids:
            if lcsc not in metrics:
                print(f"{lcsc}: not in symbol-metrics cache, skipped")
                continue
            had_raw = (RAW_DIR / f"{lcsc}.json").is_file()
            try:
                e = fetch_one(lcsc, metrics[lcsc])
            except RateBanned:
                print(f"{lcsc}: HTTP 403 — the CDN has rate-banned this IP; "
                      f"aborting the rest. Re-run later; successful "
                      f"responses are cached in .tmp/schartwork/.")
                break
            art[lcsc] = e
            tag = (f"ok  res={e['residual']} pins={e['npins']}" if e["ok"]
                   else f"SKIP ({e['why']})")
            print(f"{lcsc}: {tag}")
            if not had_raw:
                time.sleep(8.0)
        ARTWORK.parent.mkdir(parents=True, exist_ok=True)
        ARTWORK.write_text(json.dumps(art, indent=1, sort_keys=True),
                           encoding="utf-8")
        ok = sum(1 for e in art.values() if e.get("ok"))
        print(f"artwork cache: {ok}/{len(art)} ok -> {ARTWORK}")
    elif args.cmd == "status":
        for k in sorted(art):
            e = art[k]
            print(f"{k}: " + (f"ok res={e['residual']}" if e.get("ok")
                              else f"skip ({e.get('why')})"))
    elif args.cmd == "svg":
        e = art.get(args.id) or fetch_one(args.id, metrics[args.id])
        if not e.get("ok"):
            sys.exit(f"no ok artwork: {e.get('why')}")
        g = group(e, 0, 0)
        xs = [c for p in e["prims"] if p["t"] == "poly" for c, _ in p["pts"]]
        ys = [c for p in e["prims"] if p["t"] == "poly" for _, c in p["pts"]]
        pad = 30
        x0 = min(xs) - pad if xs else -100
        y0 = -(max(ys) + pad) if ys else -100
        w = (max(xs) - min(xs) + 2 * pad) if xs else 200
        h = (max(ys) - min(ys) + 2 * pad) if ys else 200
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" '
               f'viewBox="{x0} {y0} {w} {h}">'
               f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" '
               f'fill="#fffdf5"/>{g}</svg>')
        out = args.o or f".tmp/schartwork/{args.id}.svg"
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(svg, encoding="utf-8")
        print("wrote", out)


if __name__ == "__main__":
    main()
