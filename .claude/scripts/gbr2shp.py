"""Minimal RS-274X -> shapely renderer for EasyEDA Pro release Gerbers.

Promoted 2026-10-09 from the stratos2-comms-v2 analysis (where it measured the RF copper,
the rev A3/A4 Gerber diffs and the exported-file DFM). Used by gbrdiff.py (--xor) and
fabdfm.py. render(txt) -> one shapely geometry for the whole layer, polarity applied.

Handles: FS/MO, apertures C/R/O/P and aperture macros (primitives 1, 4, 20, 21, with $n
variables and simple arithmetic), G54Dnn selects, D01/D02/D03, G01/G02/G03 + G75 arcs
(I/J offsets), G36/G37 regions (multiple contours, cut-ins healed with make_valid),
LPD/LPC polarity (applied in order).
"""
import math, re
from shapely.geometry import Point, Polygon, LineString, box
from shapely.ops import unary_union
from shapely import affinity, make_valid

def _ev(expr, var):
    e = expr.strip()
    e = re.sub(r'\$(\d+)', lambda m: repr(var.get(int(m.group(1)), 0.0)), e)
    e = e.replace('x', '*').replace('X', '*')
    return float(eval(e, {"__builtins__": {}}))

def _macro_geom(body, params):
    var = {i + 1: p for i, p in enumerate(params)}
    pos, neg = [], []
    for st in [s.strip() for s in body.split('*') if s.strip()]:
        if st.startswith('0 ') or st.startswith('0,') and False:
            continue
        if re.match(r'\$\d+\s*=', st):
            k, v = st.split('=', 1); var[int(k[1:])] = _ev(v, var); continue
        f = [x for x in st.split(',')]
        code = int(float(f[0]))
        a = [_ev(x, var) for x in f[1:]]
        g = None
        if code == 1:                       # circle: exp, dia, cx, cy[, rot]
            g = Point(a[2], a[3]).buffer(a[1] / 2, 32)
            if len(a) > 4 and a[4]: g = affinity.rotate(g, a[4], origin=(0, 0))
        elif code == 4:                     # outline: exp, n, x0,y0..xn,yn, rot
            n = int(a[1]); pts = [(a[2 + 2*i], a[3 + 2*i]) for i in range(n + 1)]
            g = make_valid(Polygon(pts))
            if a[2 + 2*(n+1)]: g = affinity.rotate(g, a[2 + 2*(n+1)], origin=(0, 0))
        elif code == 20:                    # vector line: exp, w, x1,y1,x2,y2, rot
            w, x1, y1, x2, y2, rot = a[1:7]
            L = math.hypot(x2 - x1, y2 - y1)
            if L > 0:
                ang = math.atan2(y2 - y1, x2 - x1)
                g = affinity.rotate(box(0, -w/2, L, w/2), ang, origin=(0, 0), use_radians=True)
                g = affinity.translate(g, x1, y1)
                if rot: g = affinity.rotate(g, rot, origin=(0, 0))
        elif code == 21:                    # center line: exp, w, h, cx, cy, rot
            w, h, cx, cy, rot = a[1:6]
            g = box(cx - w/2, cy - h/2, cx + w/2, cy + h/2)
            if rot: g = affinity.rotate(g, rot, origin=(0, 0))
        if g is None or g.is_empty: continue
        (pos if a[0] == 1 else neg).append(g)
    g = unary_union(pos)
    if neg: g = g.difference(unary_union(neg))
    return g

def _std_ap(kind, params):
    if kind == 'C': return Point(0, 0).buffer(params[0] / 2, 32), ('C', params[0])
    if kind == 'R': return box(-params[0]/2, -params[1]/2, params[0]/2, params[1]/2), ('R', params[0], params[1])
    if kind == 'O':
        w, h = params[:2]; r = min(w, h) / 2
        if w >= h: core = LineString([(-(w/2 - r), 0), (w/2 - r, 0)])
        else: core = LineString([(0, -(h/2 - r)), (0, h/2 - r)])
        return core.buffer(r, 32), ('O', w, h)
    if kind == 'P':
        d, n = params[0], int(params[1]); rot = params[2] if len(params) > 2 else 0
        pts = [(d/2*math.cos(math.radians(rot + 360*i/n)), d/2*math.sin(math.radians(rot + 360*i/n))) for i in range(n)]
        return Polygon(pts), ('P', d, n)
    raise ValueError(kind)

def _arc_pts(x0, y0, x1, y1, i, j, cw, seg=0.01):
    cx, cy = x0 + i, y0 + j
    r = math.hypot(x0 - cx, y0 - cy)
    a0 = math.atan2(y0 - cy, x0 - cx); a1 = math.atan2(y1 - cy, x1 - cx)
    if cw:
        while a1 >= a0: a1 -= 2*math.pi
    else:
        while a1 <= a0: a1 += 2*math.pi
    if abs(x0 - x1) < 1e-9 and abs(y0 - y1) < 1e-9: a1 = a0 + (-2*math.pi if cw else 2*math.pi)
    n = max(2, int(abs(a1 - a0) * r / seg) + 1)
    return [(cx + r*math.cos(a0 + (a1 - a0)*k/n), cy + r*math.sin(a0 + (a1 - a0)*k/n)) for k in range(n + 1)]

def render(txt, return_parts=False):
    macros, aps = {}, {}
    dec, unit = 6, 1.0
    cur = None; x = y = 0.0; interp = 'G01'
    region = None; contour = []
    layers = []                    # list of (polarity, [geoms])
    pol = 'D'; bucket = []
    def flush():
        nonlocal bucket
        if bucket: layers.append((pol, bucket)); bucket = []
    for blk in re.finditer(r'%([^%]*)%|([^%*]*)\*', txt, re.S):
        ext, word = blk.group(1), blk.group(2)
        if ext is not None:
            e = ext.strip()
            if e.startswith('AM'):
                name, body = e[2:].split('*', 1); macros[name] = body; continue
            for st in [s.strip() for s in e.split('*') if s.strip()]:
                m = re.match(r'FSLAX(\d)(\d)Y', st)
                if m: dec = int(m.group(2))
                if st.startswith('MOIN'): unit = 25.4
                if st.startswith('MOMM'): unit = 1.0
                if st in ('LPD', 'LPC'):
                    flush(); pol = st[2]
                m = re.match(r'ADD(\d+)([A-Za-z_][\w.]*),?(.*)', st)
                if m:
                    code, kind, ps = int(m.group(1)), m.group(2), m.group(3)
                    params = [float(v) for v in ps.split('X')] if ps else []
                    if kind in ('C', 'R', 'O', 'P'): aps[code] = _std_ap(kind, params)
                    else: aps[code] = (_macro_geom(macros[kind], params), ('M', kind))
            continue
        w = (word or '').strip()
        if not w or w.startswith('G04'): continue
        m = re.match(r'(?:G54)?D(\d+)$', w)
        if m and int(m.group(1)) >= 10:
            cur = aps[int(m.group(1))]; continue
        if w.startswith('G36'): region = []; contour = []; continue
        if w.startswith('G37'):
            if contour: region.append(contour)
            polys = []
            for c in region:
                if len(c) >= 3:
                    polys.append(make_valid(Polygon(c)).buffer(0))
            if polys: bucket.append(unary_union(polys))
            region = None; continue
        for g in ('G01', 'G02', 'G03'):
            if w.startswith(g): interp = g; w = w[3:]
        if w.startswith('G75') or w.startswith('G74'): continue
        m = re.match(r'(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0?([123])$', w)
        if not m: continue
        nx = int(m.group(1)) / 10**dec * unit if m.group(1) else x
        ny = int(m.group(2)) / 10**dec * unit if m.group(2) else y
        ii = int(m.group(3)) / 10**dec * unit if m.group(3) else 0.0
        jj = int(m.group(4)) / 10**dec * unit if m.group(4) else 0.0
        d = m.group(5)
        if interp == 'G01': path = [(x, y), (nx, ny)]
        else: path = _arc_pts(x, y, nx, ny, ii, jj, interp == 'G02')
        if region is not None:
            if d == '2':
                if contour: region.append(contour)
                contour = [(nx, ny)]
            elif d == '1':
                if not contour: contour = [(x, y)]
                contour.extend(path[1:])
        elif d == '1':
            g, desc = cur
            if desc[0] == 'C':
                bucket.append(LineString(path).buffer(desc[1] / 2, 16))
            else:   # non-circular stroke: sweep approximated by hull of start/end flashes
                for (ax, ay), (bx, by) in zip(path, path[1:]):
                    bucket.append(unary_union([affinity.translate(g, ax, ay), affinity.translate(g, bx, by)]).convex_hull)
        elif d == '3':
            bucket.append(affinity.translate(cur[0], nx, ny))
        x, y = nx, ny
    flush()
    out = None
    for p, gs in layers:
        u = unary_union(gs)
        if out is None: out = u if p == 'D' else u.difference(u)
        else: out = out.union(u) if p == 'D' else out.difference(u)
    return out
