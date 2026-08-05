#!/usr/bin/env python3
"""schsync.py -- read the LIVE schematic back and diff it against the IR.

The missing direction of the pipeline. schlayout/schgen are one-way
(plan -> IR -> sheet) and schgen WIPES the sheet, so any edit made by hand in
EasyEDA is destroyed on the next run. This script makes the loop
bidirectional so the sheet can be co-edited:

    pull   snapshot the live sheet          -> live.json
    diff   live vs ir.json                  -> what changed, in both directions
    guard  non-zero exit if the live sheet has edits the IR does not know
           about (schgen calls this before it wipes anything)
    fp     one cheap call: document identity + a hash of its source, so a
           watcher can ask "did anything change?" ~100x cheaper than a pull
           (schwatch.py polls this; the hash is computed IN THE APP so only
           ~40 bytes cross the bridge)

Design notes, all from measured behaviour:
  * Parts are matched by DESIGNATOR. schgen forces designator == IR part id,
    so it is the stable key; position is only a tie-breaker for parts whose
    designator changed.
  * Components come from the API (`supplierId` is NOT in the document source);
    wires come from the SOURCE (`sch_PrimitiveWire.get` returned null for 27
    of 208 ids -- it is flaky, the source read is not).
  * Source y = -(API y); everything here is normalised to API coordinates.
  * The PADS netlist is the electrical ground truth but its export can exceed
    the gateway's 30 s window on a big sheet, so it is OPTIONAL: geometry and
    part diffs still work without it.

Usage:
    python .claude/scripts/schsync.py pull  [-o boards/<b>/live.json]
    python .claude/scripts/schsync.py diff  boards/<b>/ir.json [live.json]
    python .claude/scripts/schsync.py guard boards/<b>/ir.json
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from edabridge import ex, preflight                     # noqa: E402

MOVE_TOL = 1.0          # units; below this a part counts as unmoved
# Above this many marker adds+removals the diff summarises instead of
# enumerating: a regenerate rewrites every marker, and 261 rows of it
# buries the one edit the user actually made.
MARKER_DETAIL_MAX = 25
MARKER_PART = "pid8a0e77bacb214e"   # every net port / power / ground glyph

# The API READS BACK a rotation that is the mirror of the one passed to
# create(): measured over 83 parts -- 0->0 (40x), 90->270 (42x), 270->90 (1x).
# Comparing raw read-back against the IR reported EVERY vertical passive as
# "rotated", which is a false diff that would bury the user's real edits.
# The map is an involution, so the same table converts either way.
ROT_READ = {0: 0, 90: 270, 180: 180, 270: 90}


def console_utf8() -> None:
    """Make stdout survive LCSC data on a Windows console.

    Manufacturer fields come back as e.g. 'YAGEO(国巨)' -- 80 of 593 rows on
    the Stratos-2 sheet -- and the default cp1252 console raises
    UnicodeEncodeError mid-print. That killed the diff CLI outright and would
    have killed the watcher loop on the first LCSC part it reported.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


# ----------------------------------------------------------- fingerprint --

# Two independent rolling hashes (FNV-1a + djb2) plus the byte length. All
# three are computed INSIDE the renderer, so a poll transfers ~40 bytes
# instead of the whole document source -- the difference between a watcher
# that can run every few seconds and one that cannot.
#
# No "\n" appears in any JS string literal here: the gateway double-unescapes
# those and the snippet dies with "Invalid or unexpected token"
# (memory easyeda-bridge-newline-escape-bug).
#
# Verified live 2026-08-02 with NO document open: getCurrentDocumentInfo()
# returns {documentType: -1, uuid: "tab_page1"} for the project-list tab, and
# getDocumentSource() THROWS there ("Cannot destructure property 'message'"),
# which the gateway turns into an HTTP 500. A watcher polling every few
# seconds hits that state constantly -- whenever the user closes a tab -- so
# the type is checked BEFORE the source is read, and the read is wrapped
# anyway.
#
# DOCHEAD IS EXCLUDED, and this is the whole reason the watcher works.
# Measured on the live Stratos-2 sheet: six polls of an UNTOUCHED document
# gave six different hashes. The document's first record regenerates
# `client` (a fresh 16-hex id), `updateTime` and `version` (ms timestamps) on
# EVERY serialise call:
#   A ..."client":"9d0970c63047add8" ... "updateTime":1785692182791...
#   B ..."client":"98d5fe71d55f2055" ... "updateTime":1785692182880...
# All three are fixed-width, so the byte length never moved (1538508 every
# time) and a length check would have missed it entirely. With DOCHEAD
# dropped, two reads 4 s apart are BYTE-IDENTICAL -- so everything else in
# the source is stable and safe to hash.
_FP_JS = (
    "const d = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
    "const t = (d && d.documentType) || 0;"
    "const u = (d && d.uuid) || '';"
    "const n = (d && (d.name || d.friendlyName)) || '';"
    "if (t <= 0) return JSON.stringify([u, t, n, 0, '']);"
    "let src = null;"
    "try { src = await eda.sys_FileManager.getDocumentSource(); }"
    " catch (e) { src = null; }"
    "if (!src) return JSON.stringify([u, t, n, 0, '']);"
    "const NL = String.fromCharCode(10);"
    "let h1 = 2166136261, h2 = 5381, len = 0;"
    "for (const ln of src.split(NL)) {"
    " if (ln.indexOf('{\"type\":\"DOCHEAD\"}') === 0) continue;"
    " len += ln.length;"
    " for (let i = 0; i < ln.length; i++) { const c = ln.charCodeAt(i);"
    "  h1 ^= c; h1 = Math.imul(h1, 16777619);"
    "  h2 = (Math.imul(h2, 33) + c) | 0; } }"
    "return JSON.stringify([u, t, n, len,"
    " (h1 >>> 0).toString(16) + '-' + (h2 >>> 0).toString(16)]);"
)


def fingerprint() -> dict:
    """Identity + content hash of the ACTIVE document, in one bridge call.

    `getDocumentSource()` only ever returns the document that is active in
    the app, so this is inherently "whatever tab the user is looking at" --
    the caller is responsible for checking `uuid` before attributing a
    change to a particular board.
    """
    uuid, dtype, name, size, digest = json.loads(ex(_FP_JS, timeout=60))
    return {"uuid": uuid, "type": int(dtype or 0), "name": name,
            "bytes": int(size or 0), "hash": f"{size}:{digest}"}


# ------------------------------------------------------------------ pull --

def live_parts() -> list[dict]:
    """Every component on the sheet, via the API (supplierId included)."""
    ids = json.loads(ex("return JSON.stringify("
                        "await eda.sch_PrimitiveComponent.getAllPrimitiveId());",
                        timeout=90))
    out: list[dict] = []
    for k in range(0, len(ids), 50):
        rows = json.loads(ex(
            "const ids=" + json.dumps(ids[k:k + 50]) + "; const o=[];"
            "for (const i of ids){ const c ="
            " await eda.sch_PrimitiveComponent.get(i);"
            " if(!c) continue;"
            " const op = c.otherProperty||{};"
            " o.push([c.designator, c.supplierId||'', c.x, c.y, c.rotation||0,"
            "         c.mirror?1:0, c.uniqueId||'', c.subPartName||'',"
            "         (c.component&&c.component.name)||'',"
            "         c.manufacturerId||'', c.manufacturer||'',"
            "         (c.footprint&&c.footprint.name)||'',"
            "         op.Value||'', c.name||'']); }"
            "return JSON.stringify(o);", timeout=150))
        for (d, sup, x, y, rot, mir, uid, sub, cname,
             mpn, mfr, fp, val, nm) in rows:
            if sub == MARKER_PART:
                continue          # net port / power / ground glyph, not a part
            out.append({"des": d, "lcsc": sup, "x": x, "y": y,
                        "rot": ROT_READ.get(int(rot) % 360, rot),
                        "mirror": bool(mir), "uniqueId": uid,
                        "subPart": sub, "name": cname,
                        # value-bearing fields: a user changing a resistor
                        # value or swapping a footprint is a REAL design edit
                        # and was invisible when only lcsc/x/y/rot were read
                        "mpn": mpn, "mfr": mfr, "footprint": fp,
                        "value": val, "label": nm})
    return out


def live_markers() -> list[dict]:
    """Net ports / power / ground glyphs -- the user can add these by hand."""
    ids = json.loads(ex("return JSON.stringify("
                        "await eda.sch_PrimitiveComponent.getAllPrimitiveId());",
                        timeout=90))
    out: list[dict] = []
    for k in range(0, len(ids), 50):
        rows = json.loads(ex(
            "const ids=" + json.dumps(ids[k:k + 50]) + "; const o=[];"
            "for (const i of ids){ const c ="
            " await eda.sch_PrimitiveComponent.get(i);"
            " if(!c||c.subPartName!=='" + MARKER_PART + "') continue;"
            " o.push([(c.component&&c.component.name)||'', c.net||'',"
            "         c.x, c.y, c.rotation||0]); }"
            "return JSON.stringify(o);", timeout=150))
        for kind, net, x, y, rot in rows:
            out.append({"kind": kind, "net": net, "x": x, "y": y, "rot": rot})
    return out


def live_frames() -> list[dict]:
    """Block frame rectangles (schgen's titled boxes).

    These are `sch_PrimitiveRectangle`, a different primitive class from
    components and wires, so nothing else in the pull sees them. Without this
    the mirror could not tell that a sheet had NO frames at all -- measured on
    Stratos-2 2026-08-03, where the frames were absent while the IR still
    described 21 of them.
    """
    ids = json.loads(ex("return JSON.stringify("
                        "await eda.sch_PrimitiveRectangle.getAllPrimitiveId()"
                        " || []);", timeout=60))
    out: list[dict] = []
    for k in range(0, len(ids), 50):
        rows = json.loads(ex(
            "const ids=" + json.dumps(ids[k:k + 50]) + "; const o=[];"
            "for (const i of ids){ const r ="
            " await eda.sch_PrimitiveRectangle.get(i);"
            " if(!r) continue;"
            " o.push([r.topLeftX, r.topLeftY, r.width, r.height]); }"
            "return JSON.stringify(o);", timeout=120))
        # Fields are topLeftX/topLeftY -- NOT x/y (which read back null and
        # silently produced 21 position-less frames). topLeftY comes back
        # NEGATED relative to the value passed to create(), the same
        # convention as the document source, so it is flipped here and
        # everything downstream stays in API/schematic coordinates.
        for x, y, w, h in rows:
            out.append({"x": x, "y": -y, "w": w, "h": h})
    return out


def live_texts() -> list[dict]:
    """Free text primitives -- the block frame TITLES schgen draws.

    Same class of omission as frames: a different primitive type, invisible
    to every other reader here, and without them the live mirror shows 21
    unlabelled boxes.
    """
    ids = json.loads(ex("return JSON.stringify("
                        "await eda.sch_PrimitiveText.getAllPrimitiveId()"
                        " || []);", timeout=60))
    out: list[dict] = []
    for k in range(0, len(ids), 50):
        rows = json.loads(ex(
            "const ids=" + json.dumps(ids[k:k + 50]) + "; const o=[];"
            "for (const i of ids){ const t ="
            " await eda.sch_PrimitiveText.get(i);"
            " if(!t) continue;"
            " o.push([t.x, t.y, t.content||'', t.fontSize||12]); }"
            "return JSON.stringify(o);", timeout=120))
        # Text y is ALREADY in API convention (negative, like parts) --
        # unlike sch_PrimitiveRectangle.topLeftY, which comes back flipped.
        # The field is `content`, not `text` (`text` reads back empty, the
        # same silent-null trap the rectangles had).
        for x, y, txt, size in rows:
            if txt:
                out.append({"x": x, "y": y, "text": txt, "size": size})
    return out


def live_wires() -> list[dict]:
    """Wire segments with their net names, parsed from the document source."""
    src = ex("return await eda.sys_FileManager.getDocumentSource();",
             timeout=150)
    net_of: dict = {}
    segs: list[dict] = []
    for rec in (src or "").split("\n"):
        if "||" not in rec:
            continue
        head, _, pay = rec.partition("||")
        try:
            head = json.loads(head)
            pay = json.loads(pay.rstrip("|"))
        except Exception:                              # noqa: BLE001
            continue
        t = head.get("type")
        if t == "ATTR" and pay.get("key") in ("NET", "Name"):
            if pay.get("parentId"):
                net_of.setdefault(pay["parentId"], pay.get("value"))
        elif t == "LINE":
            segs.append({"group": pay.get("lineGroup"),
                         # source y is negated relative to the API
                         "line": [pay["startX"], -pay["startY"],
                                  pay["endX"], -pay["endY"]]})
    for s in segs:
        s["net"] = net_of.get(s.pop("group"))
    return segs


def live_netlist_opt() -> dict | None:
    """PADS netlist, or None when the export exceeds the bridge window."""
    try:
        import schlint
        return schlint.live_netlist()
    except Exception as exc:                           # noqa: BLE001
        print(f"  note - netlist export unavailable ({type(exc).__name__});"
              " diffing geometry and parts only")
        return None


def pull() -> dict:
    preflight()
    parts = live_parts()
    markers = live_markers()
    wires = live_wires()
    frames = live_frames()
    texts = live_texts()
    nets = live_netlist_opt()
    return {"parts": parts, "markers": markers, "wires": wires,
            "frames": frames, "texts": texts,
            "netlist": {k: sorted(v) for k, v in (nets or {}).items()} or None}


# -------------------------------------------------------------- baseline --

# Fields compared verbatim between a baseline snapshot and the live sheet.
# The IR is a LOSSY model of the sheet -- it knows nothing about values,
# footprints, mirroring or hand-placed markers -- so diffing against the IR
# can only ever surface changes the plan happens to model. The baseline is a
# full snapshot of what we last wrote, so ANY human edit shows up, including
# kinds of edit this script was never taught about.
TRACKED = ("des", "lcsc", "x", "y", "rot", "mirror",
           "mpn", "mfr", "footprint", "value")


def _key(p: dict) -> str:
    """Stable identity: uniqueId survives a rename, the designator does not."""
    return p.get("uniqueId") or f"@{p.get('des')}"


def _mkey(m: dict) -> tuple:
    """Marker identity, QUANTISED -- coordinates carry float noise.

    Markers are compared as whole tuples (unlike parts, which get a MOVE_TOL
    band per field), so raw floats made them a false-positive engine: the API
    returns 899.9999999999999 on one pull and 900.0000000000001 on the next,
    and a diff of the UNTOUCHED live sheet reported "37 markers added, 37
    removed" -- every sync, forever. Measured deltas were +/-0.000000.
    The grid is 10 units, so rounding to MOVE_TOL cannot hide a real move.
    """
    return (m.get("kind"), m.get("net"),
            round((m.get("x") or 0) / MOVE_TOL) * MOVE_TOL,
            round((m.get("y") or 0) / MOVE_TOL) * MOVE_TOL)


# How each class of edit gets folded back in. This is the SKILL.md
# absorb-vs-solver-signal table made machine-readable, so the panel and the
# agent classify an edit the same way instead of each re-deciding.
#   plan     teach plan.json to PRODUCE this, then regenerate
#   solver   the layout rule was wrong; fix the template, never copy the x/y
#   derived  solver output, not an intent -- regenerating reproduces it
ABSORB = {
    "SCHEMA": "derived",
    "PART ADDED": "plan", "PART DELETED": "plan", "RENAMED": "plan",
    "LCSC": "plan", "MPN": "plan", "MFR": "plan", "FOOTPRINT": "plan",
    "VALUE": "plan", "NET ADDED": "plan", "NET DELETED": "plan",
    "NET CHANGED": "plan",
    "X": "solver", "Y": "solver", "ROT": "solver", "MIRROR": "solver",
    "MARKER ADDED": "derived", "MARKER GONE": "derived", "WIRES": "derived",
    "MARKERS": "derived", "FRAMES": "derived",
}


def changes_structured(base: dict, live: dict) -> list[dict]:
    """Every difference between what we last wrote and what is there now.

    Returns records, not prose, so the watcher can journal them, the panel
    can group them and a future delta-applier can consume them directly.
    """
    # Identity keying must be SYMMETRIC. _key falls back to the designator
    # when uniqueId is missing, but applying that per-side compares
    # "@U10" against "gge2" and reports every part as DELETED+ADDED -- 202
    # phantom edits right after a clean schgen run, because schgen's baseline
    # snapshot carries uniqueId "" while a watcher pull carries real ids.
    # One side unable to speak about identity means BOTH sides key by
    # designator (same principle as the field guard below).
    def _usable_uids(parts):
        return any((p.get("uniqueId") or "") for p in parts)

    bparts, lparts = base.get("parts", []), live.get("parts", [])
    key = _key if (_usable_uids(bparts) and _usable_uids(lparts)) \
        else (lambda p: f"@{p.get('des')}")
    b = {key(p): p for p in bparts}
    lv = {key(p): p for p in lparts}
    out: list[dict] = []

    def rec(kind, des, text, **kw):
        out.append({"kind": kind, "des": des, "text": text,
                    "absorb": ABSORB.get(kind, "plan"), **kw})

    # A snapshot taken before a field existed has it None on EVERY part.
    # Comparing that against a current pull reported 593 phantom edits on the
    # Stratos-2 sheet ("MFR U10 'ADI(...)' -> None") purely because the older
    # side never captured mpn/mfr/footprint -- enough to bury a real edit and
    # to make schgen's guard refuse to regenerate. One-sided-and-total means
    # "this snapshot cannot speak to that field", which is not an edit.
    skip: set[str] = set()
    for f in TRACKED:
        if f in ("des", "x", "y"):
            continue
        bv = [p.get(f) for p in b.values()]
        lval = [p.get(f) for p in lv.values()]
        if bv and lval and all(v is None for v in bv) \
                and any(v is not None for v in lval):
            skip.add(f)
        elif bv and lval and all(v is None for v in lval) \
                and any(v is not None for v in bv):
            skip.add(f)
    if skip:
        rec("SCHEMA", None,
            f"SCHEMA        baseline predates {', '.join(sorted(skip))} "
            f"-- those fields not compared (re-baseline to enable)",
            fields=sorted(skip))

    for k in sorted(set(lv) - set(b)):
        rec("PART ADDED", lv[k].get("des"),
            f"PART ADDED    {lv[k].get('des')} ({lv[k].get('lcsc')})",
            lcsc=lv[k].get("lcsc"), x=lv[k].get("x"), y=lv[k].get("y"))
    for k in sorted(set(b) - set(lv)):
        rec("PART DELETED", b[k].get("des"),
            f"PART DELETED  {b[k].get('des')} ({b[k].get('lcsc')})",
            lcsc=b[k].get("lcsc"))
    for k in sorted(set(b) & set(lv)):
        for f in TRACKED:
            if f in skip:
                continue
            ov, nv = b[k].get(f), lv[k].get(f)
            if f in ("x", "y"):
                if abs((ov or 0) - (nv or 0)) <= MOVE_TOL:
                    continue
            elif ov == nv:
                continue
            name = lv[k].get("des") or k
            kind = "RENAMED" if f == "des" else f.upper()
            rec(kind, name, f"{kind:13} {name:12} {ov!r} -> {nv!r}",
                field=f, old=ov, new=nv,
                x=lv[k].get("x"), y=lv[k].get("y"))
    # A section MISSING from a snapshot ("markers" absent because that
    # snapshot predates marker capture) is not a mass deletion. Reporting it
    # as one produced 261 phantom "MARKER GONE" rows -- the same failure mode
    # as the verifier that once cried "all 51 nets disconnected" off a
    # transient empty read (memory easyeda-verifier-needs-degenerate-guard).
    # Absent key = cannot speak to it. Present-but-emptied = a real, and very
    # loud, change -- so the two are deliberately NOT collapsed together.
    if "markers" not in base or "markers" not in live:
        rec("SCHEMA", None, "SCHEMA        one snapshot has no markers "
                            "section -- markers not compared")
    else:
        bm = sorted(_mkey(m) for m in base["markers"])
        lm = sorted(_mkey(m) for m in live["markers"])
        gained, lost = sorted(set(lm) - set(bm)), sorted(set(bm) - set(lm))
        if len(gained) + len(lost) > MARKER_DETAIL_MAX:
            rec("MARKERS", None,
                f"MARKERS       {len(gained)} added, {len(lost)} removed "
                f"(bulk change -- see live.json)",
                added=len(gained), removed=len(lost))
        else:
            for m in gained:
                rec("MARKER ADDED", None,
                    f"MARKER ADDED  {m[0]} {m[1]} at ({m[2]},{m[3]})",
                    net=m[1], x=m[2], y=m[3])
            for m in lost:
                rec("MARKER GONE", None,
                    f"MARKER GONE   {m[0]} {m[1]} at ({m[2]},{m[3]})",
                    net=m[1], x=m[2], y=m[3])
    if "frames" in base and "frames" in live:
        nb, nl = len(base["frames"]), len(live["frames"])
        if nb != nl:
            rec("FRAMES", None,
                f"FRAMES        {nb} -> {nl} block frame rectangle(s)",
                old=nb, new=nl)
    if "wires" not in base or "wires" not in live:
        rec("SCHEMA", None, "SCHEMA        one snapshot has no wires section "
                            "-- wires not compared")
    else:
        # A wire with no net is legitimate state -- EasyEDA leaves `net`
        # empty/None on an orphan segment (e.g. a fragment left behind when a
        # stub-wired symbol is dragged). Sorting (None, ...) against (str, ...)
        # raises TypeError and took the whole watcher down with
        # bridge:"error", which reads as a connectivity fault rather than a
        # stray wire. Normalise to "" so a netless wire is diffable, not fatal.
        def _wkey(w):
            return (w.get("net") or "", tuple(w["line"]))

        bw = sorted(_wkey(w) for w in base["wires"])
        lw = sorted(_wkey(w) for w in live["wires"])
        add, rm = len(set(lw) - set(bw)), len(set(bw) - set(lw))
        if add or rm:
            rec("WIRES", None, f"WIRES         {add} segment(s) added, "
                               f"{rm} removed (redraw or hand-routing)",
                added=add, removed=rm)
    if base.get("netlist") and live.get("netlist"):
        for n in sorted(set(live["netlist"]) - set(base["netlist"])):
            rec("NET ADDED", None, f"NET ADDED     {n}", net=n)
        for n in sorted(set(base["netlist"]) - set(live["netlist"])):
            rec("NET DELETED", None, f"NET DELETED   {n}", net=n)
        for n in sorted(set(base["netlist"]) & set(live["netlist"])):
            g = sorted(set(live["netlist"][n]) - set(base["netlist"][n]))
            lo = sorted(set(base["netlist"][n]) - set(live["netlist"][n]))
            if g or lo:
                rec("NET CHANGED", None, f"NET {n}: +{g} -{lo}",
                    net=n, gained=g, lost=lo)
    return out


def diff_baseline(base: dict, live: dict) -> list[str]:
    """Human-readable form of changes_structured (kept for callers/tests)."""
    return [c["text"] for c in changes_structured(base, live)]


# ------------------------------------------------------------------ diff --

def ir_netlist(ir: dict) -> dict:
    nets: dict = {}
    for p in ir["parts"]:
        for pin, net in (p.get("nets") or {}).items():
            nets.setdefault(net, set()).add(f"{p['id']}.{pin}")
    return {k: sorted(v) for k, v in nets.items()}


def diff(ir: dict, live: dict) -> dict:
    """Categorise every difference. 'live_only' == the user's edits."""
    irp = {p["id"]: p for p in ir["parts"]}
    lvp = {p["des"]: p for p in live["parts"] if p["des"]}

    added = sorted(set(lvp) - set(irp))       # user placed something new
    removed = sorted(set(irp) - set(lvp))     # user deleted something
    moved, rotated, resourced = [], [], []
    for d in sorted(set(irp) & set(lvp)):
        a, b = irp[d], lvp[d]
        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
        if abs(dx) > MOVE_TOL or abs(dy) > MOVE_TOL:
            moved.append({"des": d, "from": [a["x"], a["y"]],
                          "to": [b["x"], b["y"]], "delta": [dx, dy]})
        if (b["rot"] or 0) != (a.get("rot") or 0):
            rotated.append({"des": d, "from": a.get("rot", 0), "to": b["rot"]})
        if b["lcsc"] and a.get("lcsc") and b["lcsc"] != a["lcsc"]:
            resourced.append({"des": d, "from": a["lcsc"], "to": b["lcsc"]})

    out = {"parts_added": added, "parts_removed": removed, "moved": moved,
           "rotated": rotated, "resourced": resourced,
           "nets_added": [], "nets_removed": [], "nets_changed": []}

    if live.get("netlist"):
        want, got = ir_netlist(ir), live["netlist"]
        out["nets_added"] = sorted(set(got) - set(want))
        out["nets_removed"] = sorted(set(want) - set(got))
        for n in sorted(set(want) & set(got)):
            if set(want[n]) != set(got[n]):
                out["nets_changed"].append({
                    "net": n,
                    "gained": sorted(set(got[n]) - set(want[n])),
                    "lost": sorted(set(want[n]) - set(got[n]))})
    return out


def report(d: dict) -> int:
    """Print a human diff; return the number of live-side changes."""
    n = 0
    rows = [
        ("PARTS ADDED on the sheet (not in the plan)", d["parts_added"]),
        ("PARTS REMOVED from the sheet (still in the plan)",
         d["parts_removed"]),
        ("NETS ADDED on the sheet", d["nets_added"]),
        ("NETS REMOVED from the sheet", d["nets_removed"]),
    ]
    for title, items in rows:
        if items:
            n += len(items)
            print(f"  {title}: {', '.join(items)}")
    for m in d["moved"]:
        n += 1
        print(f"  MOVED    {m['des']:12} {m['from']} -> {m['to']}")
    for r in d["rotated"]:
        n += 1
        print(f"  ROTATED  {r['des']:12} {r['from']} -> {r['to']}")
    for r in d["resourced"]:
        n += 1
        print(f"  RESOURCED {r['des']:11} {r['from']} -> {r['to']}")
    for c in d["nets_changed"]:
        n += 1
        print(f"  NET {c['net']}: +{c['gained']} -{c['lost']}")
    if not n:
        print("  live sheet matches the IR -- no hand edits to preserve")
    return n


# ------------------------------------------------------------------ main --

def main(argv: list[str]) -> int:
    console_utf8()
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]

    if cmd in ("fp", "fingerprint"):
        preflight()
        print(json.dumps(fingerprint()))
        return 0

    if cmd == "pull":
        live = pull()
        out = pathlib.Path(argv[argv.index("-o") + 1]) if "-o" in argv else None
        txt = json.dumps(live, indent=1)
        if out:
            out.write_text(txt, encoding="utf-8")
            print(f"wrote {out} -- {len(live['parts'])} parts, "
                  f"{len(live['wires'])} wire segments, "
                  f"netlist={'yes' if live['netlist'] else 'NO'}")
        else:
            print(txt)
        return 0

    if cmd in ("changes", "baseline"):
        if len(argv) < 3:
            print("need a baseline.json path")
            return 2
        path = pathlib.Path(argv[2])
        if cmd == "baseline":
            path.write_text(json.dumps(pull(), indent=1), encoding="utf-8")
            print(f"baseline written: {path}")
            return 0
        base = json.loads(path.read_text(encoding="utf-8"))
        live = (json.loads(pathlib.Path(argv[3]).read_text(encoding="utf-8"))
                if len(argv) > 3 and not argv[3].startswith("-") else pull())
        ch = changes_structured(base, live)
        if "--json" in argv:
            print(json.dumps(ch, indent=1))
            return 1 if ("--strict" in argv and ch) else 0
        print(f"changes since {path.name}:")
        for c in ch:
            print(f"  [{c['absorb']:7}] {c['text']}")
        if not ch:
            print("  none -- the sheet is exactly as we last wrote it")
        return 1 if ("--strict" in argv and ch) else 0

    if cmd in ("diff", "guard"):
        if len(argv) < 3:
            print("need an ir.json")
            return 2
        ir = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8"))
        if len(argv) > 3 and not argv[3].startswith("-"):
            live = json.loads(
                pathlib.Path(argv[3]).read_text(encoding="utf-8"))
        else:
            live = pull()
        d = diff(ir, live)
        print("live vs IR:")
        n = report(d)
        if cmd == "guard" and n:
            print(f"\nGUARD: {n} live edit(s) are NOT in the plan.\n"
                  "  Regenerating would DESTROY them. Fold them into the plan\n"
                  "  first (see the schematic-generation skill, 'Co-editing'),\n"
                  "  or re-run with --force to overwrite deliberately.")
            return 1
        return 0

    print(f"unknown command {cmd!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
