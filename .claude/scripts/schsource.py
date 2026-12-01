#!/usr/bin/env python3
"""schsource.py -- bulk-write schematic primitives via the DOCUMENT SOURCE.

Why this exists: `createNetFlag`/`createNetPort` do not scale. Measured on
Stratos-2 (2026-08-02) they cost ~1.6 s isolated, >7 s once ~30 markers
exist and ~148 s on a wired sheet -- the cost tracks how populated the
target NET already is, so ~240 markers is unreachable by incremental creates
at any batch size or ordering. Three full redraws died there.

`sys_FileManager.setDocumentSource(src)` writes an entire document in ~3 s
(checkpoint/restore proves it), so markers are emitted as source records and
written in ONE call. Wires (~0.1 s) and text (~0.02 s) have no such cliff and
stay on the incremental API.

Verified source grammar (V2.2.47.7, probed live):
  * records are newline-separated `HEADER||PAYLOAD|`
  * `{"type":"DOCHEAD"}||{...,"version":"<ms>","updateTime":<ms>,...}`
  * COMPONENT ||{partId,x,y,rotation,isMirror,attrs,zIndex}
    followed by its ATTR records (parentId = component id)
  * **source y = -(api y)** -- the source stores y negated (verified against
    live getAllPrimitiveId/get positions)
  * a net flag/port is partId `pid8a0e77bacb214e` with Symbol/Device UUIDs
    selecting the glyph:
        Ground  Symbol 5a04179c2e59c24d  Device bbbb47569522557e
        Power   Symbol 4d6a6f2231aae9ab  Device 52c27dc535d56491
        Port    Symbol 027c9755ceb54869  Device f6e947dffb8a5809
    flags carry Relevance + "Global Net Name" + Name; ports carry Name +
    Footprint(null).
  * tickets must be unique and increasing; ids are 16 hex chars.

**The glyph UUIDs above are V2.2.47.7's and are WRONG on V3.2.209** (2026-12-01,
Stratos 2 Compute). The update moved every marker glyph to a new Symbol UUID and
migrated the existing pages in place. A page bulk-written afterwards with the old
UUIDs drew and read back correctly ("verified: 0 -> 112 marker glyphs"), but the app
listed all 112 markers as one schematic-DRC **fatal error**, "Abnormal data (... please finish
cleaning first)", and `getNetlistFile` returned null in every format from then on.
Device UUIDs also differ from one API creation to the next. So `add_markers` no
longer trusts a table: `calibrate_glyphs()` creates one marker of each kind through the
API on the target page, copies the UUIDs (and any extra attribute keys) the app gives
them, and deletes them. After the write, the app's own fatal-error count must not rise
(`drc_fatal()`); if it does, the pre-write source is restored and the caller falls back
to API creation.

setDocumentSource returns a BOOLEAN and can enter a refusing state where it
returns false in ~1 ms even for the document's own source -- always check it
and verify by read-back (an EasyEDA restart clears that state).
"""
from __future__ import annotations

import base64
import json
import pathlib
import secrets
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from edabridge import ex                               # noqa: E402

MARKER_PART = "pid8a0e77bacb214e"
GLYPH = {
    "Ground": ("5a04179c2e59c24d", "bbbb47569522557e"),
    "Power": ("4d6a6f2231aae9ab", "52c27dc535d56491"),
    "Port": ("027c9755ceb54869", "f6e947dffb8a5809"),
}
# --- rotation tables, MEASURED from API-created markers at rot 0/90/180/270
# (2026-08-02). Two independent traps live here, and getting either wrong
# renders vertical-exit markers pointing the wrong way (user-caught):
#
#  1. the API's `rot` argument is NOT the source `rotation` field -- the
#     source y-flip reverses the sense, so 90 and 270 swap;
#  2. the Symbol and Name attributes carry their OWN offset, align and
#     rotation per orientation; they do not simply inherit the component's.
API2SRC_ROT = {0: 0, 90: 270, 180: 180, 270: 90}

# source rotation -> (dx, dy, align, rot) for the Symbol attr (all kinds)
SYM_AT = {
    0: (0, 30, "LEFT_BOTTOM", 0),
    90: (30, 0, "LEFT_BOTTOM", 90),
    180: (0, -30, "RIGHT_TOP", 0),
    270: (-30, 0, "RIGHT_TOP", 90),
}
# source rotation -> (dx, dy, align, rot) for a net PORT's Name attr
PORT_NAME_AT = {
    0: (-45, 0, "RIGHT_MIDDLE", 0),
    90: (0, 45, "RIGHT_MIDDLE", 90),
    180: (45, 0, "LEFT_MIDDLE", 0),
    270: (0, -45, "LEFT_MIDDLE", 90),
}
# source rotation -> (dx, dy, rot) for a FLAG's Name / Global Net Name attrs
# (always CENTER_MIDDLE; the glyph hangs on opposite sides for Ground vs Power)
FLAG_NAME_AT = {
    "Ground": {0: (0, 25, 0), 90: (25, 0, 90),
               180: (0, -25, 0), 270: (-25, 0, 90)},
    "Power": {0: (0, -15, 0), 90: (-15, 0, 90),
              180: (0, 15, 0), 270: (15, 0, 90)},
}


def _id() -> str:
    return secrets.token_hex(8)


def _rec(head: dict, payload: dict) -> str:
    return (json.dumps(head, separators=(",", ":")) + "||"
            + json.dumps(payload, separators=(",", ":")) + "|")


def _attr(ticket: int, parent: str, key: str, value, x=None, y=None,
          align=None, rot=None, z=1, extra: dict | None = None) -> str:
    p = {"x": x, "y": y, "rotation": rot, "color": None, "fontFamily": None,
         "fontSize": None, "fontWeight": None, "italic": None,
         "underline": None, "align": align, "value": value,
         "keyVisible": None, "valueVisible": None, "key": key,
         "fillColor": None, "parentId": parent, "zIndex": z}
    if extra:
        p.update(extra)
    return _rec({"type": "ATTR", "ticket": ticket, "id": _id()}, p)


CAL_NETS = {"Ground": "SCHSRC_CAL_G", "Power": "SCHSRC_CAL_P",
            "Port": "SCHSRC_CAL_N"}
KNOWN_KEYS = {"Symbol", "Device", "Name", "Global Net Name", "Relevance",
              "Footprint"}


def calibrate_glyphs() -> dict | None:
    """The Symbol/Device UUIDs the RUNNING app gives each marker kind.

    Creates one Ground flag, one Power flag and one Port through the API far off
    the drawing on the ACTIVE page, reads their records back from the source,
    then deletes them (verified gone). Returns {kind: (sym, dev, extra)}, where
    `extra` is [(key, zIndex)] for any attribute the app adds beyond the ones
    `marker_records` writes (V3.2.209 adds Description, and 3D Model* on
    Power), or None if any step failed."""
    nl = "String.fromCharCode(10)"
    js = ("const made = {};"
          "const g = await eda.sch_PrimitiveComponent.createNetFlag('Ground',"
          f" '{CAL_NETS['Ground']}', -20000, 20000, 0);"
          "const p = await eda.sch_PrimitiveComponent.createNetFlag('Power',"
          f" '{CAL_NETS['Power']}', -20200, 20000, 0);"
          "const n = await eda.sch_PrimitiveComponent.createNetPort('IN',"
          f" '{CAL_NETS['Port']}', -20400, 20000, 0);"
          "const pid = c => c ? (c.primitiveId || (c.getState_PrimitiveId"
          " && c.getState_PrimitiveId())) : null;"
          "made.Ground = pid(g); made.Power = pid(p); made.Port = pid(n);"
          "const ids = Object.values(made).filter(Boolean);"
          "const src = await eda.sys_FileManager.getDocumentSource();"
          f"const lines = src.split({nl}).filter(l => ids.some(i =>"
          " l.includes(i)));"
          "let del = false; if (ids.length)"
          " del = await eda.sch_PrimitiveComponent.delete(ids);"
          "const src2 = await eda.sys_FileManager.getDocumentSource();"
          "const left = ids.filter(i => src2.includes(i)).length;"
          "return JSON.stringify({made: made, lines: lines, del: del,"
          " left: left});")
    try:
        res = json.loads(ex(js, timeout=120))
    except Exception as exc:                              # noqa: BLE001
        print(f"  glyph calibration failed: {exc}")
        return None
    if res.get("left"):
        print(f"  glyph calibration: {res['left']} calibration marker(s) "
              "NOT deleted -- delete SCHSRC_CAL_* by hand")
        return None
    out: dict = {}
    for kind, cid in res["made"].items():
        if not cid:
            print(f"  glyph calibration: the app refused to create a {kind}")
            return None
        sym = dev = None
        extra = []
        for ln in res["lines"]:
            head, _, body = ln.partition("||")
            if body.endswith("|"):
                body = body[:-1]
            try:
                b = json.loads(body)
            except ValueError:
                continue
            if b.get("parentId") != cid:
                continue
            if b.get("key") == "Symbol":
                sym = b.get("value")
            elif b.get("key") == "Device":
                dev = b.get("value")
            elif b.get("key") not in KNOWN_KEYS:
                extra.append((b.get("key"), b.get("zIndex")))
        if not (sym and dev):
            print(f"  glyph calibration: no Symbol/Device read for {kind}")
            return None
        out[kind] = (sym, dev, extra)
    changed = [k for k in out if out[k][0] != GLYPH[k][0]]
    print("  glyph calibration: " + ", ".join(
        f"{k} {out[k][0][:8]}/{out[k][1][:8]}" for k in out)
        + (f" (Symbol differs from the V2 table for {changed})"
           if changed else ""))
    return out


def drc_fatal() -> int | None:
    """The app's own schematic-DRC fatal-error count (project-wide), or None.

    The one check that sees 'Abnormal data': a marker record the app cannot
    resolve reads back fine and passes every count, and only this says so."""
    js = ("const r = await eda.sch_Drc.check(false, false, true);"
          "if (!Array.isArray(r)) return -1; let n = 0;"
          "for (const e of r) if (e && e.type === 'fatalError')"
          " n += (e.count || 1); return n;")
    try:
        n = int(ex(js, timeout=120))
    except Exception as exc:                              # noqa: BLE001
        print(f"  schematic DRC unavailable: {exc}")
        return None
    return None if n < 0 else n


def marker_records(markers: list[dict], ticket: int, zbase: int,
                   glyphs: dict | None = None) -> tuple:
    """Source records for net flags/ports.

    `markers` items: {kind: Ground|Power|Port, net, x, y, rot} in API coords
    (y is negated on the way in, per the verified convention). `glyphs` is
    `calibrate_glyphs()` output; without it the V2 table is used."""
    out: list[str] = []
    for i, m in enumerate(markers):
        kind = m["kind"]
        if glyphs and kind in glyphs:
            sym, dev, extra = glyphs[kind]
        else:
            (sym, dev), extra = GLYPH[kind], []
        cid = _id()
        sx, sy = m["x"], -m["y"]                    # API -> source y flip
        srot = API2SRC_ROT[m.get("rot", 0) % 360]   # and the 90<->270 swap
        out.append(_rec({"type": "COMPONENT", "ticket": ticket, "id": cid},
                        {"partId": MARKER_PART, "x": sx, "y": sy,
                         "rotation": srot, "isMirror": False,
                         "attrs": {}, "zIndex": zbase + i}))
        ticket += 1
        sdx, sdy, salign, srotate = SYM_AT[srot]
        out.append(_attr(ticket, cid, "Symbol", sym, sx + sdx, sy + sdy,
                         salign, srotate, 1, {"locked": False}))
        ticket += 1
        out.append(_attr(ticket, cid, "Device", dev, z=9))
        ticket += 1
        if kind == "Port":
            ndx, ndy, nalign, nrot = PORT_NAME_AT[srot]
            out.append(_attr(ticket, cid, "Name", m["net"], sx + ndx,
                             sy + ndy, nalign, nrot, 2, {"locked": False}))
            ticket += 1
            out.append(_attr(ticket, cid, "Footprint", None, z=10))
            ticket += 1
        else:
            out.append(_attr(ticket, cid, "Relevance", "[]", z=None))
            ticket += 1
            ndx, ndy, nrot = FLAG_NAME_AT[kind][srot]
            nx, ny = sx + ndx, sy + ndy
            out.append(_attr(ticket, cid, "Global Net Name", m["net"],
                             nx, ny, "CENTER_MIDDLE", nrot, 2,
                             {"locked": False}))
            ticket += 1
            out.append(_attr(ticket, cid, "Name", m["net"], nx, ny,
                             "CENTER_MIDDLE", nrot, 14))
            ticket += 1
        for key, z in extra:            # what the app's own marker carries
            out.append(_attr(ticket, cid, key, None, z=z))
            ticket += 1
    return out, ticket


def read_source() -> str:
    src = ex("const s = await eda.sys_FileManager.getDocumentSource();"
             "return s;", timeout=120)
    if not src:
        raise SystemExit("getDocumentSource returned null")
    return src


def write_source(src: str) -> bool:
    """setDocumentSource via base64 (the gateway mangles \\n in literals)."""
    b64 = base64.b64encode(src.encode("utf-8")).decode("ascii")
    js = ("const bytes = Uint8Array.from(atob('" + b64 + "'),"
          " c => c.charCodeAt(0));"
          "const src = new TextDecoder().decode(bytes);"
          "try { const r = await eda.sys_FileManager.setDocumentSource(src);"
          "      return JSON.stringify({ok: r}); }"
          "catch(e){ return JSON.stringify({ok:false, error:String(e)}); }")
    res = json.loads(ex(js, timeout=240))
    if res.get("error"):
        print("  setDocumentSource threw:", res["error"])
    return bool(res.get("ok"))


def max_ticket(src: str) -> int:
    t = 0
    for ln in src.split("\n"):
        if ln.startswith('{"type"'):
            try:
                t = max(t, json.loads(ln.partition("||")[0]).get("ticket", 0))
            except Exception:                          # noqa: BLE001
                pass
    return t


def bump_head(src: str, ms: int) -> str:
    """DOCHEAD version/updateTime must move forward or the write is a no-op
    risk; keep the app's own client id."""
    parts = src.split("||")
    head_line, sep, rest = parts[1].partition("|\n")
    head = json.loads(head_line)
    head["updateTime"] = ms
    head["version"] = str(ms)
    parts[1] = json.dumps(head, separators=(",", ":")) + sep + rest
    return "||".join(parts)


def append_records(src: str, recs: list[str]) -> str:
    """Splice records onto a document source.

    The stream's LAST record carries no trailing '|' while every other one
    does (verified live). Appending naively therefore leaves the previous
    final record unterminated and setDocumentSource silently returns false --
    so terminate the old tail and un-terminate the new one."""
    src = src.rstrip("\n")
    if not src.endswith("|"):
        src += "|"
    body = "\n".join(recs)
    return src + "\n" + (body[:-1] if body.endswith("|") else body)


def hide_net_labels(src: str, keep_one: set | None = None) -> tuple[str, int]:
    """Turn OFF the auto net-name text EasyEDA paints on every wire segment.

    `sch_PrimitiveWire.create(line, net)` attaches a NET attribute with
    `valueVisible:true`, so a net's name is repeated on EVERY segment --
    colliding with pin names, port names and itself (user crops 2026-08-02:
    CAN_TERM_MID stacked four deep over its own wire). Where a stub end
    already carries a port, a Ground/Power symbol or a caption, the wire text
    is pure duplication.

    `keep_one` is the set of nets that have NO marker of their own: EasyEDA
    re-shows a label on those (verified -- hiding all 372 left exactly the 14
    marker-less nets re-labelled), and a net with no visible name anywhere is
    genuinely unreadable. Those keep their FIRST label and lose the rest.
    Connectivity is never touched -- only visibility."""
    keep_one = keep_one or set()
    kept: set = set()
    out: list[str] = []
    n = 0
    for ln in src.split("\n"):
        if ln.startswith('{"type":"ATTR"') and '"key":"NET"' in ln:
            head, sep, payload = ln.partition("||")
            trail = ""
            if payload.endswith("|"):
                payload, trail = payload[:-1], "|"
            d = json.loads(payload)
            if d.get("key") == "NET":
                net = d.get("value")
                first = net in keep_one and net not in kept
                if first:
                    kept.add(net)
                want_vis = bool(first)
                if bool(d.get("valueVisible")) != want_vis:
                    d["valueVisible"] = want_vis
                    n += 1
                    ln = (head + sep
                          + json.dumps(d, separators=(",", ":")) + trail)
        out.append(ln)
    return "\n".join(out), n


def wipe_document() -> bool:
    """Empty the sheet in ONE write: keep DOCHEAD + CANVAS, drop the rest.

    The incremental wipe (delete every primitive in batches) is the slowest
    and least stable phase of a redraw -- deleting a 321-component sheet
    disconnected the EDA window outright (2026-08-02). This is instant."""
    src = read_source()
    lines = src.split("\n")
    head = lines[0]
    canvas = next((l for l in lines if l.startswith('{"type":"CANVAS"')), None)
    if canvas is None:
        raise SystemExit("no CANVAS record in document source")
    if canvas.endswith("|"):
        canvas = canvas[:-1]
    minimal = head + "\n" + canvas
    ms = int(json.loads(minimal.split("||")[1]
                        .partition("|\n")[0])["updateTime"]) + 2000
    return write_source(bump_head(minimal, ms))


def add_markers(markers: list[dict], keep_one: set | None = None,
                hide_labels: bool = True, retries: int = 2) -> bool:
    """Append markers to the live document in ONE write. Returns success.

    Also thins the redundant per-wire net text in the same write (no extra
    round trip); `keep_one` are the marker-less nets that keep one label.

    VERIFIES BY READ-BACK. setDocumentSource returning True is NOT evidence
    the write persisted (memory: easyeda-writes-need-readback-not-return-
    value). Verified 2026-08-05 on the N600 sheet: this returned True and
    printed "+120 markers, 356027 -> 563150 bytes", schgen went on to report
    a clean VERIFY PASS, and the live document contained ZERO marker glyphs
    -- a schematic with no power/ground symbols and no net ports at all. The
    netlist check could not catch it because connectivity is name-driven, so
    every net was still electrically correct while being invisible."""
    want = len(markers)
    glyphs = calibrate_glyphs()
    if glyphs is None:
        print("  glyph calibration failed -- falling back to API creation "
              "(the V2 UUID table is wrong on V3.2.209)")
        return False
    fatal_before = drc_fatal()
    for attempt in range(retries + 1):
        src = read_source()
        before = src.count(MARKER_PART)
        work = src
        if hide_labels:
            work, changed = hide_net_labels(work, keep_one)
            print(f"  thinned {changed} wire net label(s)")
        t = max_ticket(work) + 1
        recs, _ = marker_records(markers, t, 3000, glyphs)
        new = append_records(work, recs)
        ms = int(json.loads(
            new.split("||")[1].partition("|\n")[0])["updateTime"])
        new = bump_head(new, ms + 1000)
        print(f"  bulk: +{want} markers, {len(src)} -> {len(new)} bytes")
        ok = write_source(new)
        after = read_source().count(MARKER_PART)
        if after >= before + want:
            print(f"  verified: {before} -> {after} marker glyph(s) on sheet")
            fatal_after = drc_fatal()
            if (fatal_before is not None and fatal_after is not None
                    and fatal_after > fatal_before):
                print(f"  the app flags the written markers as ABNORMAL DATA "
                      f"(schematic DRC fatal {fatal_before} -> {fatal_after}; "
                      "the netlist export would return null). Restoring the "
                      "pre-write source.")
                write_source(src)
                back = read_source().count(MARKER_PART)
                print(f"  restore: {after} -> {back} marker glyph(s) "
                      f"(expected {before})")
                return False
            if fatal_after is not None:
                print(f"  schematic DRC fatal errors: {fatal_after}")
            return True
        if after != before:            # partial landing -- do NOT re-append,
            print(f"  PARTIAL marker write: {before} -> {after}, "     # that
                  f"expected {before + want}. Not retrying (would "    # would
                  f"duplicate). Inspect the sheet.")                   # dupe
            return False
        print(f"  marker write reported {ok} but did NOT persist "
              f"({before} glyphs before and after) -- "
              f"retry {attempt + 1}/{retries}")
    return False


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    markers = json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8"))
    ok = add_markers(markers)
    print("setDocumentSource:", ok)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
