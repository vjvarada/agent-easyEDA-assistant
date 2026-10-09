#!/usr/bin/env python3
"""netmove.py -- move a net from one pin of a component to another, surgically,
across ALL FOUR places the assignment is recorded.

Why this exists (2026-08-25): re-assigning one MCU pin had no cheap path. The
schematic pipeline is one-way and `schgen` WIPES, so "change a pin" meant a full
regenerate -- and this board's committed IR predates the current solver, so a
plain recompile moves ~30 parts. Pushing the result to the PCB would then need
Update-PCB-from-Schematic, which on this board re-places every unlocked part
off-board and strips locks. So a two-character change to a pin number implied
re-doing a placement. That is the wrong shape for "minor iterations", which is
what a schematic actually gets between reviews.

The assignment lives in four places and ALL FOUR must move together, or the next
tool to read one of them silently reverts the change:

  1. boards/<b>/plan.json     nets[].connections  "U1.GPIO9"   <- SOURCE OF TRUTH
  2. boards/<b>/expected.json {net: ["U1.13", ...]}            <- schlint's assertion
  3. the live SCHEMATIC       stub wire + net-port marker at the pin
  4. the live PCB             PAD_NET record for that component+pad

(1) is what a regenerate reads, so a change that skips it survives exactly until
someone runs schgen. (2) is what proves the sheet matches intent, so skipping it
makes the verifier fail on correct work. (3) is the actual connectivity. (4) is
what the router and DRC see -- and the PCB does NOT learn it from the schematic
without a sync we are not allowed to run here.

## The mechanisms, all verified live on V3.2.149 before this was written

**PCB.** Pad->net is a document-source record:
    ["PAD_NET", <componentId>, <padNumber>, "e<N>"] || {"padNet":"<NET>",...}
Every pad has one **including unconnected pads**, whose `padNet` is the empty
string -- so a move is swapping a string between two records that already exist.
Nothing is created and no id is invented. The 4th field is deterministic on this
footprint (`e = 128 - padNumber`, checked across all 61 pads of the QFN-60) but
this tool never computes it: it reads the record that is there. It must not, in
particular, use `pcb_PrimitivePad.modify({net})` -- that DETACHES the pad.

**Schematic.** A stub is a WIRE (a bare `{zIndex}` container) whose geometry and
whose `NET` label attribute hang off it by `parentId`, plus a net-port COMPONENT
(`partId: pid8a0e77bacb214e`) sitting 30 units outboard of the pin -- rotation 0
on a west-facing pin, 180 on an east-facing one. `sch_PrimitiveWire.modify` can
move the stub's `line`, so the wire (and the label riding on it) is MOVED, not
rebuilt. The port has to be delete+create: `modify()` refuses ports.

Connectivity is name-driven -- a wire's `net` argument is a global label -- so
the stub only has to touch its pin and carry the right name. It does NOT have to
reach anything. That is what makes this surgical instead of a routing problem.

## What it refuses to do

- move onto a pin that already carries a net (endpoint-touch MERGES nets in this
  editor, and a merge destroys the absorbed net silently)
- accept a pin name the vendor symbol does not define (pin ROLES come from the
  symbol/datasheet, never from the net a board happens to put on a pin)
- run when the live document is not the board's own (checks `board.json`, and
  its `projectUuid` when recorded: a Save-As copy keeps the parent's document
  uuids, so only the PROJECT tells stratos2-comms from stratos2-comms-v2)
- write anything without a checkpoint of BOTH documents

## Swapping two pins (`--swap U1.35<->U1.37`)

The move refuses a target pin that carries a net, so a swap could only go
through a spare pin in three moves -- and the plan edit is a text replace, so
the detour also rewrites that spare pin's no-connect entry and any history
list naming it. A swap moves NO geometry: each pin keeps its stub and its port
position, the stub is renamed to the other net and the port recreated with the
other name; the two PAD_NET records trade strings in one write; plan.json,
expected.json and ir.json are edited structurally (only the two nets' pin lists
and U1's pin->net map), never by text replace.

Usage:
  python netmove.py --board <b> --move "NET:U1.PINNAME->U1.PINNAME" [--move ...]
  python netmove.py --board <b> --swap "U1.35<->U1.37"     # numbers or names
  python netmove.py --board <b> --move ... --apply
Dry run is the default and prints every one of the four edits.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from edabridge import ex, exj, preflight  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PORT_PART_ID = "pid8a0e77bacb214e"   # the net-port marker glyph
STUB = 30                            # pin -> port distance, units (measured)
PREVIEW = "http://localhost:3737"


def board_dir(board):
    p = pathlib.Path("boards") / board
    if not p.is_dir():
        sys.exit(f"no board directory {p}")
    return p


def parse_move(s):
    m = re.match(r"^\s*([^:]+)\s*:\s*(\w+)\.(\S+?)\s*->\s*(\w+)\.(\S+?)\s*$", s)
    if not m:
        sys.exit(f"--move must look like NET:U1.GPIO9->U1.GPIO25   (got {s!r})")
    net, d1, p1, d2, p2 = m.groups()
    if d1 != d2:
        sys.exit("moving between different components is not supported "
                 f"({d1} -> {d2}): that is a netlist change, not a pin move")
    return {"net": net.strip(), "des": d1, "from_pin": p1, "to_pin": p2}


def parse_swap(s):
    m = re.match(r"^\s*(\w+)\.(\S+?)\s*<->\s*(\w+)\.(\S+?)\s*$", s)
    if not m:
        sys.exit(f"--swap must look like U1.35<->U1.37   (got {s!r})")
    d1, p1, d2, p2 = m.groups()
    if d1 != d2:
        sys.exit(f"swapping between different components ({d1}, {d2}) is a "
                 f"netlist change, not a pin swap")
    return {"des": d1, "pins": [p1, p2]}


def resolve_pin(des, lcsc, by_name, by_num, nm):
    """(number, name) for a pin given by either; exits on an unknown pin."""
    if nm in by_name:
        return by_name[nm], nm
    if nm in by_num:
        return nm, by_num[nm]
    sys.exit(f"{des} ({lcsc}) has no pin named {nm!r}. Pin names come from "
             f"the vendor symbol; check pinmap.json / symbol-metrics.json.")


def symbol_pins(board, lcsc):
    """{pin_name: pin_number} from the measured symbol cache (vendor names).

    boards/<b>/pinmap.json when the board has one, else the shared measured
    cache (cache/symbol-metrics.json `pinnames`) -- neither comms board has a
    pinmap.json, so without the fallback this tool could not run on them."""
    by_name, by_num = {}, {}
    pmf = board_dir(board) / "pinmap.json"
    if pmf.exists():
        pm = json.loads(pmf.read_text(encoding="utf-8"))
        if lcsc not in pm:
            sys.exit(f"{lcsc} not in pinmap.json -- run schlayout --measure first")
        pairs = [(str(e[0]), str(e[1])) for e in pm[lcsc]["pins"]]
    else:
        sm = json.loads((pathlib.Path(__file__).resolve().parent / "cache" /
                         "symbol-metrics.json").read_text(encoding="utf-8"))
        if lcsc not in sm or not sm[lcsc].get("pinnames"):
            sys.exit(f"{lcsc} has no pinmap.json entry and no measured pin "
                     f"names in cache/symbol-metrics.json -- run "
                     f"schlayout --measure {lcsc}")
        pairs = [(str(k), str(v)) for k, v in sm[lcsc]["pinnames"].items()]
    for num, name in pairs:
        by_name.setdefault(name, num)
        by_num[num] = name
    return by_name, by_num


def check_project(bj):
    """Refuse when board.json records a projectUuid and the open project is
    another one (a Save-As copy shares every document uuid with its parent)."""
    want = bj.get("projectUuid")
    if not want:
        return
    got = exj("const p = await eda.dmt_Project.getCurrentProjectInfo();"
              "return JSON.stringify(p ? p.uuid : null);")
    if got != want:
        sys.exit(f"the open project is {str(got)[:8]}..., not this board's "
                 f"{want[:8]}... (board.json projectUuid) -- refusing")


def lcsc_of(board, des):
    ir = json.loads((board_dir(board) / "ir.json").read_text(encoding="utf-8"))
    for c in (ir.get("parts") or ir.get("components") or []):
        if c.get("id") == des or c.get("designator") == des:
            return c.get("lcsc")
    sys.exit(f"{des} not found in ir.json")


def doc_info():
    return exj("return JSON.stringify("
               "await eda.dmt_SelectControl.getCurrentDocumentInfo());")


def activate(uuid):
    exj("const t = await eda.dmt_EditorControl.openDocument(%s);"
        "if (t) await eda.dmt_EditorControl.activateDocument(t);"
        "await new Promise(r=>setTimeout(r,1200));"
        "return JSON.stringify(await eda.dmt_SelectControl"
        ".getCurrentDocumentInfo());" % json.dumps(uuid))
    got = doc_info()
    if got.get("uuid") != uuid:
        sys.exit(f"could not activate {uuid} (active is {got.get('uuid')})")
    return got


def checkpoint(note):
    import urllib.request
    try:
        req = urllib.request.Request(
            PREVIEW + "/api/checkpoint",
            data=json.dumps({"note": note}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read()).get("id")
    except Exception as e:                                    # noqa: BLE001
        print(f"  checkpoint FAILED: {e}")
        return None


# ---------------------------------------------------------------- schematic

def sch_state(des, net, from_num, to_num):
    """Pin coords + the stub wire and port that currently serve `net`."""
    return json.loads(ex("""
const DES=%s, NET=%s, FROM=%s, TO=%s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
let comp=null;
for(let i=0;i<ids.length && !comp;i+=200){
  const b = await eda.sch_PrimitiveComponent.get(ids.slice(i,i+200));
  for(const c of (b||[])) if(c && c.designator===DES){ comp=c; break; }
}
if(!comp) return JSON.stringify({err:'component '+DES+' not found'});
const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(comp.primitiveId);
let from=null, to=null;
for(const p of (pins||[])){
  const n = String(p.pinNumber!=null?p.pinNumber:p.number);
  if(n===FROM) from={x:p.x,y:p.y,rot:p.rotation,name:p.name};
  if(n===TO)   to  ={x:p.x,y:p.y,rot:p.rotation,name:p.name};
}
// Every wire carrying this net. NOTE: sch_PrimitiveWire.getAllPrimitiveId(net)
// takes a net argument and SILENTLY RETURNS 0 RESULTS -- verified 2026-08-25
// against wires whose .net reads exactly 'CAM1_TRIG'. Enumerate everything and
// filter here; an empty list from the filtered call reads identically to "this
// net has no wires", which is how a stub that plainly exists goes missing.
const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const wires=[];
for(let i=0;i<wids.length;i+=120){
  const b = await eda.sch_PrimitiveWire.get(wids.slice(i,i+120));
  for(const w of (b||[])) if(w && w.net===NET)
    wires.push({id:w.primitiveId, line:w.line, net:w.net});
}
// net-port markers of this net (component whose Name attr == NET)
const ports=[];
for(let i=0;i<ids.length;i+=200){
  const b = await eda.sch_PrimitiveComponent.get(ids.slice(i,i+200));
  for(const c of (b||[])){
    if(!c) continue;
    if((c.subPartName||c.partId)!==%s) continue;
    ports.push({id:c.primitiveId, x:c.x, y:c.y, rot:c.rotation, net:c.net,
                kind:(c.component&&c.component.name)||''});
  }
}
return JSON.stringify({comp:{x:comp.x,y:comp.y}, from:from, to:to,
                       wires:wires, ports:ports, npins:(pins||[]).length});
""" % (json.dumps(des), json.dumps(net), json.dumps(from_num),
       json.dumps(to_num), json.dumps(PORT_PART_ID))))


def stub_for_pin(wires, pin):
    """The wire whose line has an endpoint ON the pin."""
    out = []
    for w in wires:
        ln = w.get("line") or []
        pts = ln if isinstance(ln[0], list) else [ln[i:i + 2]
                                                  for i in range(0, len(ln), 2)]
        for p in pts:
            if abs(p[0] - pin["x"]) < 0.6 and abs(p[1] - pin["y"]) < 0.6:
                out.append(w)
                break
    return out


def outward(pin):
    """Unit direction the stub leaves the pin, from the pin's own rotation."""
    r = int(round((pin.get("rot") or 0))) % 360
    return {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}.get(r, (1, 0))


def port_dir(port):
    """createNetPort direction of an existing marker ('Netport-IN' -> 'IN').

    The replacement must be the SAME glyph: a hard-coded 'BI' turned two of
    stratos2-comms-v2's Netport-IN markers into bidirectional pennants in a
    sheet where every port is IN (schgen's convention)."""
    kind = (port or {}).get("kind") or ""
    d = kind.rsplit("-", 1)[-1].upper()
    return d if d in ("IN", "OUT", "BI") else "BI"


def restub(wire, line, net, port_id, px, py, rot, direction="BI"):
    """Set a stub wire's line + net, recreate its net port, normalise the stub.

    Shared by --move (new line on the target pin) and --swap (same line, other
    net). Returns False when a zero-length segment survives."""
    ok = True
    # createNetPort REWRITES the wire it lands on: verified 2026-08-25, a
    # stub set to [990,-335, 960,-335] came back as
    # [995,-335, 995,-335, 960,-335, 995,-335] once the port was created --
    # the port snapped to its own attach point (995, not the 990 asked for)
    # and left a ZERO-LENGTH segment behind. A zero-length wire strands a
    # pin in the schematic while the PCB still shows the net, and a later
    # sync bricks it. The sibling move came out clean, so this is timing,
    # not determinism -- which is exactly why the wire is re-read and
    # normalised AFTER the port exists rather than before.
    #
    # The OLD PORT must be gone before anything else happens, proven by a read.
    # 2026-10-04 (stratos2-comms-v2, swap U1.35<->U1.37): modify-wire THEN
    # delete(port) left both old ports in place while every return looked fine,
    # so each stub carried two names and schlint found STACK_PRES_MCU merged
    # into FEM_LNA_EN_MCU. The same delete(id), issued on its own a minute
    # later, returned true and took. Delete first, read back, retry once, and
    # refuse to create the new port over a survivor.
    r = exj("""
const W=%s, LINE=%s, NET=%s, PORT=%s, PX=%s, PY=%s, ROT=%s, DIR=%s;
const nap = ms => new Promise(r=>setTimeout(r,ms));
if (PORT) {
  await eda.sch_PrimitiveComponent.delete(PORT);
  await nap(400);
  if (await eda.sch_PrimitiveComponent.get(PORT)) {
    await eda.sch_PrimitiveComponent.delete([PORT]);
    await nap(600);
  }
  if (await eda.sch_PrimitiveComponent.get(PORT))
    return JSON.stringify({portGone: false});
}
const w = await eda.sch_PrimitiveWire.modify(W, {line: LINE, net: NET});
const p = await eda.sch_PrimitiveComponent.createNetPort(DIR, NET, PX, PY, ROT);
await new Promise(r=>setTimeout(r,500));
let back = await eda.sch_PrimitiveWire.get(W);
const raw = back ? back.line : null;
// normalise: keep the pin end, and take the far end the PORT actually chose
let fixed = null;
if (raw && raw.length > 4) {
  const pin = LINE.slice(2);                       // [pinX, pinY]
  let far = null, best = -1;
  for (let k = 0; k + 1 < raw.length; k += 2) {
    const d = Math.abs(raw[k]-pin[0]) + Math.abs(raw[k+1]-pin[1]);
    if (d > best) { best = d; far = [raw[k], raw[k+1]]; }
  }
  fixed = [pin[0], pin[1], far[0], far[1]];
  await eda.sch_PrimitiveWire.modify(W, {line: fixed, net: NET});
  await new Promise(r=>setTimeout(r,400));
  back = await eda.sch_PrimitiveWire.get(W);
}
const L = back ? back.line : [];
let degenerate = false;
for (let k = 0; k + 3 < L.length; k += 4)
  if (L[k] === L[k+2] && L[k+1] === L[k+3]) degenerate = true;
return JSON.stringify({wireOk: !!w, portOk: !!p, raw: raw, fixed: fixed,
                       line: L, net: back ? back.net : null,
                       degenerate: degenerate});
""" % (json.dumps(wire), json.dumps(line), json.dumps(net),
       json.dumps(port_id), px,
       py, rot, json.dumps(direction)))
    if r.get("portGone") is False:
        sys.exit(f"  !! net port {port_id} would not delete -- nothing created "
                 f"for {net}. Stopping before the PCB write: restore the "
                 f"schematic checkpoint above if an earlier stub was changed.")
    print(f"  {net}: wire={r['wireOk']} port={r['portOk']} "
          f"line={r['line']} net={r['net']!r}")
    if r.get("fixed"):
        print(f"      port rewrote the stub to {r['raw']} -- normalised")
    if r.get("degenerate"):
        print(f"      !! ZERO-LENGTH SEGMENT REMAINS on {net} -- fix by "
              f"hand before any PCB sync")
        ok = False
    return ok


# ---------------------------------------------------------------------- PCB

def pcb_padnets(des):
    """{padNumber: (recordId, eField, net)} for one component, from the source."""
    return json.loads(ex("""
const DES=%s;
const NL=String.fromCharCode(10);
const src=(await eda.sys_FileManager.getDocumentSource()).split(NL);
// componentId for DES
const ids=await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
let cid=null;
for(let i=0;i<ids.length && !cid;i+=200){
  const b=await eda.pcb_PrimitiveComponent.get(ids.slice(i,i+200));
  for(const c of (b||[])) if(c && c.designator===DES){ cid=c.primitiveId; break; }
}
const out={};
for(const L of src){
  if(L.indexOf('{"type":"PAD_NET"')!==0) continue;
  const k=L.indexOf('||');
  const id=JSON.parse(JSON.parse(L.slice(0,k)).id);
  if(id[1]!==cid) continue;
  let v=L.slice(k+2); if(v.charAt(v.length-1)==='|') v=v.slice(0,-1);
  out[id[2]]=[id[3], JSON.parse(v).padNet||''];
}
return JSON.stringify({cid:cid, pads:out});
""" % json.dumps(des)))


def pcb_write_padnets(cid, changes):
    """changes: {padNumber: newNet}. Patches the PAD_NET records in place.

    setDocumentSource is a WHOLE-DOCUMENT read-modify-write, so anything the
    user draws between the read and the write is silently overwritten. That is
    not hypothetical: on 2026-08-25 this ran while the user was actively routing
    the board (it gained 228 traces during the session), and the write landed
    without collateral only because the gap is short. Luck is not a mechanism.

    So the read, the patch and the write happen in ONE bridge call, and the call
    counts LINE/VIA ids either side of the write and returns what it lost. The
    caller fails loudly on any loss rather than reporting a clean patch: a
    clobber shows up as other people's copper disappearing, which no read-back
    of the PAD_NET records themselves would ever notice.
    """
    return json.loads(ex("""
const CID=%s, CH=%s;
const NL=String.fromCharCode(10);
const idsOf = async () => {
  const a = await eda.pcb_PrimitiveLine.getAllPrimitiveId();
  const b = await eda.pcb_PrimitiveVia.getAllPrimitiveId();
  return new Set([...(a||[]), ...(b||[])]);
};
const before = await idsOf();
const lines=(await eda.sys_FileManager.getDocumentSource()).split(NL);
let hit=0;
for(let i=0;i<lines.length;i++){
  const L=lines[i];
  if(L.indexOf('{"type":"PAD_NET"')!==0) continue;
  const k=L.indexOf('||');
  const head=JSON.parse(L.slice(0,k));
  const id=JSON.parse(head.id);
  if(id[1]!==CID) continue;
  if(!(id[2] in CH)) continue;
  let v=L.slice(k+2); let tail='';
  if(v.charAt(v.length-1)==='|'){ v=v.slice(0,-1); tail='|'; }
  const body=JSON.parse(v);
  body.padNet=CH[id[2]];
  lines[i]=L.slice(0,k)+'||'+JSON.stringify(body)+tail;
  hit++;
}
const ok=await eda.sys_FileManager.setDocumentSource(lines.join(NL));
await new Promise(r=>setTimeout(r,600));
const after = await idsOf();
const lost=[...before].filter(x=>!after.has(x));
return JSON.stringify({patched:hit, setOk:ok, before:before.size,
                       after:after.size, lost:lost.length});
""" % (json.dumps(cid), json.dumps(changes))))


# --------------------------------------------------------------------- files

def patch_plan(board, moves, by_num, apply_):
    p = board_dir(board) / "plan.json"
    txt = p.read_text(encoding="utf-8")
    edits = []
    for mv in moves:
        old = f'"{mv["des"]}.{mv["from_pin"]}"'
        new = f'"{mv["des"]}.{mv["to_pin"]}"'
        n = txt.count(old)
        edits.append((old, new, n))
        if n and apply_:
            txt = txt.replace(old, new)
    if apply_:
        p.write_text(txt, encoding="utf-8")
    return edits


def patch_expected(board, moves, apply_):
    p = board_dir(board) / "expected.json"
    if not p.exists():
        return []
    d = json.loads(p.read_text(encoding="utf-8"))
    edits = []
    for mv in moves:
        refs = d.get(mv["net"])
        if refs is None:
            edits.append((mv["net"], "NET NOT IN expected.json", 0))
            continue
        old = f'{mv["des"]}.{mv["from_num"]}'
        new = f'{mv["des"]}.{mv["to_num"]}'
        n = refs.count(old)
        edits.append((old, new, n))
        if n and apply_:
            d[mv["net"]] = sorted(new if r == old else r for r in refs)
    if apply_:
        p.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n",
                     encoding="utf-8")
    return edits


def _load(p):
    txt = p.read_text(encoding="utf-8")
    return json.loads(txt), txt.endswith("\n")


def _dump(p, d, nl):
    p.write_text(json.dumps(d, indent=1, ensure_ascii=False) + ("\n" if nl else ""),
                 encoding="utf-8")


def swap_files(board, des, a, b, net_a, net_b, apply_):
    """Structural swap of pin a (net_a) <-> pin b (net_b) in plan.json (the two
    nets' pin lists, by number or by name), expected.json and ir.json (the
    part's pin->net map). Returns printable edit lines; a file that does not
    hold exactly the expected assignment is reported, never guessed at."""
    bd = board_dir(board)
    out, bad = [], []
    tok = {a[0]: b[0], b[0]: a[0], a[1]: b[1], b[1]: a[1]}   # number<->number, name<->name

    p = bd / "plan.json"
    plan, nl = _load(p)
    for net, pin in ((net_a, a), (net_b, b)):
        rows = [n for n in plan.get("nets", []) if n.get("name") == net]
        hits = [(n, i) for n in rows for i, r in enumerate(n.get("pins", []))
                if r in (f"{des}.{pin[0]}", f"{des}.{pin[1]}")]
        if len(hits) != 1:
            bad.append(f"plan.json: net {net} has {len(hits)} entries for "
                       f"{des}.{pin[0]}/{pin[1]} (want exactly 1)")
            continue
        n, i = hits[0]
        old = n["pins"][i]
        new = f"{des}.{tok[old.split('.', 1)[1]]}"
        out.append(f"plan.json     {net}: {old} -> {new}")
        n["pins"][i] = new
    if apply_ and not bad:
        _dump(p, plan, nl)

    p = bd / "expected.json"
    if p.exists():
        exp, nl = _load(p)
        for net, pin, other in ((net_a, a, b), (net_b, b, a)):
            refs = exp.get(net) or []
            old, new = f"{des}.{pin[0]}", f"{des}.{other[0]}"
            if refs.count(old) != 1:
                bad.append(f"expected.json: {net} lists {old} "
                           f"{refs.count(old)} time(s) (want 1)")
                continue
            out.append(f"expected.json {net}: {old} -> {new}")
            exp[net] = sorted(new if r == old else r for r in refs)
        if apply_ and not bad:
            _dump(p, exp, nl)

    p = bd / "ir.json"
    if p.exists():
        ir, nl = _load(p)
        part = next((c for c in (ir.get("parts") or []) if c.get("id") == des), None)
        m = (part or {}).get("nets") or {}
        if m.get(a[0]) != net_a or m.get(b[0]) != net_b:
            bad.append(f"ir.json: {des} pins {a[0]}/{b[0]} read "
                       f"{m.get(a[0])!r}/{m.get(b[0])!r}, not {net_a}/{net_b}")
        else:
            out.append(f"ir.json       {des}.nets {a[0]}: {net_a} -> {net_b}, "
                       f"{b[0]}: {net_b} -> {net_a}")
            m[a[0]], m[b[0]] = net_b, net_a
            if apply_ and not bad:
                _dump(p, ir, nl)
    return out, bad


def run_swap(args, bj):
    sw = parse_swap(args.swap)
    des = sw["des"]
    lcsc = lcsc_of(args.board, des)
    by_name, by_num = symbol_pins(args.board, lcsc)
    a, b = (resolve_pin(des, lcsc, by_name, by_num, nm) for nm in sw["pins"])
    if a[0] == b[0]:
        sys.exit("both sides of --swap are the same pin")
    blocked = []

    print("\n[PCB]")
    activate(bj["pcbUuid"])
    pn = pcb_padnets(des)
    cid, pads = pn["cid"], pn["pads"]
    print(f"  component {des} = {lcsc}, id {cid}, {len(pads)} PAD_NET records")
    if a[0] not in pads or b[0] not in pads:
        sys.exit(f"pad {a[0]} or {b[0]} has no PAD_NET record")
    net_a, net_b = pads[a[0]][1], pads[b[0]][1]
    if not net_a or not net_b or net_a == net_b:
        sys.exit(f"a swap needs two pins on two different nets; pad {a[0]} "
                 f"carries {net_a!r}, pad {b[0]} carries {net_b!r} "
                 f"(use --move for an unconnected target)")
    print(f"  pad {a[0]} ({a[1]}) {net_a!r} -> {net_b!r}")
    print(f"  pad {b[0]} ({b[1]}) {net_b!r} -> {net_a!r}")
    pcb_changes = {a[0]: net_b, b[0]: net_a}

    print("\n[SCHEMATIC]")
    activate(bj["schUuid"])
    sch_plan = []
    for pin, net, other in ((a, net_a, net_b), (b, net_b, net_a)):
        st = sch_state(des, net, pin[0], pin[0])
        if st.get("err"):
            blocked.append(st["err"])
            continue
        fp = st.get("from")
        if not fp:
            blocked.append(f"pin {pin[0]} not found on the symbol")
            continue
        stubs = stub_for_pin(st["wires"], fp)
        if len(stubs) != 1:
            blocked.append(f"{net}: expected exactly 1 stub wire of net {net} "
                           f"on pin {pin[0]}, found {len(stubs)} -- the sheet "
                           f"disagrees with the PCB, or the pin is not a simple "
                           f"stub; swap it by hand")
            continue
        dx, dy = outward(fp)
        ox, oy = fp["x"] + dx * STUB, fp["y"] + dy * STUB
        port = next((q for q in st["ports"]
                     if abs(q["x"] - ox) < 6 and abs(q["y"] - oy) < 2), None)
        if not port:
            blocked.append(f"{net}: no net-port marker found outboard of pin "
                           f"{pin[0]} near ({ox},{oy})")
            continue
        ln = stubs[0]["line"]
        pts = ln if isinstance(ln[0], list) else [ln[i:i + 2] for i in range(0, len(ln), 2)]
        far = max(pts, key=lambda q: abs(q[0] - fp["x"]) + abs(q[1] - fp["y"]))
        rot = {(1, 0): 180, (-1, 0): 0, (0, 1): 270, (0, -1): 90}[(dx, dy)]
        sch_plan.append({"net": other, "wire": stubs[0]["id"],
                         "line": [far[0], far[1], fp["x"], fp["y"]],
                         "port": port["id"], "port_xy": [port["x"], port["y"]],
                         "port_rot": rot, "dir": port_dir(port)})
        print(f"  pin {pin[0]} @{fp['x']},{fp['y']}: stub {stubs[0]['id']} "
              f"{net} -> {other} (line kept {sch_plan[-1]['line']})")
        print(f"      port {port['id']} @({port['x']},{port['y']}) -> recreate "
              f"as {other} rot {rot} dir {port_dir(port)}")
    activate(bj["pcbUuid"])          # hand the user's PCB tab back after the read

    print("\n[FILES]")
    edits, bad = swap_files(args.board, des, a, b, net_a, net_b, False)
    for e in edits:
        print(f"  {e}")
    blocked += bad
    if blocked:
        print("\nREFUSING:")
        for x in blocked:
            print(f"  - {x}")
        return 1
    if not args.apply:
        print("\ndry run -- nothing written. Re-run with --apply.")
        return 0

    print("\n[APPLY]")
    ok = True
    activate(bj["schUuid"])
    ck = checkpoint(f"pre netmove swap (schematic): {args.swap}")
    if not ck:
        sys.exit("  refusing to write without a schematic checkpoint")
    print(f"  schematic checkpoint {ck}")
    for sp in sch_plan:
        ok &= restub(sp["wire"], sp["line"], sp["net"], sp["port"],
                     sp["port_xy"][0], sp["port_xy"][1], sp["port_rot"],
                     sp["dir"])

    activate(bj["pcbUuid"])
    ck = checkpoint(f"pre netmove swap (PCB): {args.swap}")
    if not ck:
        sys.exit("  refusing to write without a PCB checkpoint")
    print(f"  PCB checkpoint {ck}")
    res = pcb_write_padnets(cid, pcb_changes)
    print(f"  PAD_NET patched={res['patched']} setDocumentSource={res['setOk']}"
          f"  copper {res['before']} -> {res['after']}")
    if res["lost"]:
        print(f"  !! the whole-document write DESTROYED {res['lost']} existing "
              f"trace/via primitive(s) -- someone edited the board between the "
              f"read and the write. RESTORE THE CHECKPOINT ABOVE.")
        ok = False
    swap_files(args.board, des, a, b, net_a, net_b, True)
    print("  plan.json + expected.json + ir.json written")

    print("\n[VERIFY]")
    after = pcb_padnets(des)["pads"]
    for pin, want in ((a, net_b), (b, net_a)):
        got = after[pin[0]][1]
        ok &= got == want
        print(f"  PCB pad {pin[0]}={got!r}  {'ok' if got == want else 'MISMATCH'}")
    activate(bj["schUuid"])
    for pin, want in ((a, net_b), (b, net_a)):
        st = sch_state(des, want, pin[0], pin[0])
        n = len(stub_for_pin(st["wires"], st["from"])) if st.get("from") else 0
        # the port count is the check that matters: two markers on one stub is
        # a SHORT between their nets, and a stub count cannot see it
        fp = st.get("from") or {}
        dx, dy = outward(fp) if fp else (1, 0)
        ox, oy = fp.get("x", 0) + dx * STUB, fp.get("y", 0) + dy * STUB
        here = [q.get("net") for q in st["ports"]
                if abs(q["x"] - ox) < 6 and abs(q["y"] - oy) < 2]
        good = n == 1 and here == [want]
        ok &= good
        print(f"  sheet pin {pin[0]}: {n} stub(s) of {want}, port(s) {here}  "
              f"{'ok' if good else 'MISMATCH'}")
    activate(bj["pcbUuid"])
    print("\nNow run:  python .claude/scripts/schlint.py "
          f"boards/{args.board}/expected.json")
    return 0 if ok else 1


# ---------------------------------------------------------------------- main

def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--move", action="append",
                   help='"NET:U1.GPIO9->U1.GPIO25", repeatable')
    g.add_argument("--swap", help='"U1.35<->U1.37" (numbers or vendor names)')
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    preflight()
    bj = json.loads((board_dir(args.board) / "board.json").read_text("utf-8"))
    check_project(bj)
    if args.swap:
        return run_swap(args, bj)
    moves = [parse_move(s) for s in args.move]

    # resolve pin NAMES to numbers against the vendor symbol
    des = moves[0]["des"]
    lcsc = lcsc_of(args.board, des)
    by_name, by_num = symbol_pins(args.board, lcsc)
    for mv in moves:
        for k in ("from_pin", "to_pin"):
            nm = mv[k]
            if nm in by_name:
                mv[k[:-3] + "num"] = by_name[nm]
            elif nm in by_num:
                mv[k[:-3] + "num"], mv[k] = nm, by_num[nm]
            else:
                sys.exit(f"{des} ({lcsc}) has no pin named {nm!r}. "
                         f"Pin names come from the vendor symbol; check "
                         f"pinmap.json.")
    print(f"component {des} = {lcsc}")
    for mv in moves:
        print(f"  {mv['net']}: {mv['from_pin']} (pin {mv['from_num']})"
              f"  ->  {mv['to_pin']} (pin {mv['to_num']})")

    # ---- PCB side: read state, validate ----
    print("\n[PCB]")
    activate(bj["pcbUuid"])
    pn = pcb_padnets(des)
    cid, pads = pn["cid"], pn["pads"]
    print(f"  component id {cid}, {len(pads)} PAD_NET records")
    pcb_changes, blocked = {}, []
    for mv in moves:
        f, t = mv["from_num"], mv["to_num"]
        if f not in pads or t not in pads:
            blocked.append(f"{mv['net']}: pad {f} or {t} has no PAD_NET record")
            continue
        cur_f, cur_t = pads[f][1], pads[t][1]
        if cur_f != mv["net"]:
            blocked.append(f"{mv['net']}: pad {f} carries {cur_f!r}, not "
                           f"{mv['net']!r}")
        if cur_t not in ("", mv["net"]):
            blocked.append(f"{mv['net']}: TARGET pad {t} already carries "
                           f"{cur_t!r} -- moving onto it would merge two nets")
        print(f"  pad {f} [{pads[f][0]}] {cur_f!r} -> ''")
        print(f"  pad {t} [{pads[t][0]}] {cur_t!r} -> {mv['net']!r}")
        pcb_changes[f], pcb_changes[t] = "", mv["net"]

    # ---- schematic side: read state, validate ----
    print("\n[SCHEMATIC]")
    activate(bj["schUuid"])
    sch_plan = []
    for mv in moves:
        st = sch_state(des, mv["net"], mv["from_num"], mv["to_num"])
        if st.get("err"):
            blocked.append(st["err"])
            continue
        fp, tp = st.get("from"), st.get("to")
        if not fp or not tp:
            blocked.append(f"{mv['net']}: pin {mv['from_num']} or "
                           f"{mv['to_num']} not found on the symbol")
            continue
        stubs = stub_for_pin(st["wires"], fp)
        if len(stubs) != 1:
            blocked.append(f"{mv['net']}: expected exactly 1 stub wire on pin "
                           f"{mv['from_num']}, found {len(stubs)} -- this pin's "
                           f"wiring is not a simple stub; move it by hand")
            continue
        dx, dy = outward(tp)
        nx, ny = tp["x"] + dx * STUB, tp["y"] + dy * STUB
        ox, oy = fp["x"] + outward(fp)[0] * STUB, fp["y"] + outward(fp)[1] * STUB
        port = next((p for p in st["ports"]
                     if abs(p["x"] - ox) < 2 and abs(p["y"] - oy) < 2), None)
        # the destination must be empty too: a marker already sitting where the
        # new port goes would overlap it, and an overlapping marker is how two
        # nets end up sharing a label.
        clash = next((p for p in st["ports"]
                      if abs(p["x"] - nx) < 2 and abs(p["y"] - ny) < 2
                      and p["id"] != (port or {}).get("id")), None)
        if clash:
            blocked.append(f"{mv['net']}: a net-port marker already sits at "
                           f"({nx},{ny}), where this move would place one")
            continue
        rot = {(1, 0): 180, (-1, 0): 0, (0, 1): 270, (0, -1): 90}[(dx, dy)]
        sch_plan.append({"mv": mv, "wire": stubs[0]["id"],
                         "line": [nx, ny, tp["x"], tp["y"]],
                         "port": port, "port_xy": [nx, ny], "port_rot": rot,
                         "from_xy": [fp["x"], fp["y"]],
                         "to_xy": [tp["x"], tp["y"]]})
        print(f"  {mv['net']}: pin {mv['from_num']} @{fp['x']},{fp['y']} "
              f"-> pin {mv['to_num']} @{tp['x']},{tp['y']}")
        # print the stored plan, never a re-derivation of it: decappull.py
        # verified `origin+offset` and wrote `snap(origin+offset)`, and the two
        # differed. What is shown must be the object that gets applied.
        print(f"      wire {stubs[0]['id']} line -> {sch_plan[-1]['line']}")
        print(f"      port {(port or {}).get('id', 'NONE FOUND')} -> "
              f"recreate at ({nx},{ny}) rot {rot}")

    # ---- files ----
    print("\n[FILES]")
    for old, new, n in patch_plan(args.board, moves, by_num, False):
        print(f"  plan.json     {old} -> {new}   ({n} occurrence(s))"
              + ("   !! NOT FOUND" if n == 0 else ""))
        if n == 0:
            blocked.append(f"plan.json has no {old}")
    for old, new, n in patch_expected(args.board, moves, False):
        print(f"  expected.json {old} -> {new}   ({n} occurrence(s))")

    if blocked:
        print("\nREFUSING:")
        for b in blocked:
            print(f"  - {b}")
        return 1
    if not args.apply:
        print("\ndry run -- nothing written. Re-run with --apply.")
        return 0

    # ---- apply ----
    print("\n[APPLY]")
    ok_sch = True
    activate(bj["schUuid"])
    ck = checkpoint(f"pre netmove (schematic): {args.move}")
    if not ck:
        sys.exit("  refusing to write without a schematic checkpoint")
    print(f"  schematic checkpoint {ck}")
    for sp in sch_plan:
        net = sp["mv"]["net"]
        ok_sch &= restub(sp["wire"], sp["line"], net,
                         (sp["port"] or {}).get("id"), sp["port_xy"][0],
                         sp["port_xy"][1], sp["port_rot"],
                         port_dir(sp["port"]))

    activate(bj["pcbUuid"])
    ck = checkpoint(f"pre netmove (PCB): {args.move}")
    if not ck:
        sys.exit("  refusing to write without a PCB checkpoint")
    print(f"  PCB checkpoint {ck}")
    res = pcb_write_padnets(cid, pcb_changes)
    print(f"  PAD_NET patched={res['patched']} setDocumentSource={res['setOk']}"
          f"  copper {res['before']} -> {res['after']}")
    if res["lost"]:
        print(f"  !! the whole-document write DESTROYED {res['lost']} existing "
              f"trace/via primitive(s) -- someone edited the board between the "
              f"read and the write. RESTORE THE CHECKPOINT ABOVE.")
        ok_sch = False

    patch_plan(args.board, moves, by_num, True)
    patch_expected(args.board, moves, True)
    print("  plan.json + expected.json written")

    # ---- verify from a path that does not share the writer's parse ----
    print("\n[VERIFY]")
    after = pcb_padnets(des)["pads"]
    ok = True
    for mv in moves:
        f, t = mv["from_num"], mv["to_num"]
        gf, gt = after[f][1], after[t][1]
        good = (gf == "" and gt == mv["net"])
        ok &= good
        print(f"  PCB pad {f}={gf!r} pad {t}={gt!r}  "
              f"{'ok' if good else 'MISMATCH'}")
    print("\nNow run:  python .claude/scripts/schlint.py "
          f"boards/{args.board}/expected.json")
    print("A moved stub leaves the sheet's net labels repainted -- finish with "
          "schgen --repair, and schwatch will show these as local edits until "
          "you rebaseline.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
