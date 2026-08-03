"""Device Standardisation helper -- the OTHER kind of part change.

    python standardize.py snapshot            # BEFORE running Device Standardisation
    python standardize.py survey              # which parts have a better official footprint
    python standardize.py repair --apply      # undo the damage DS does to identity
    python standardize.py repair --wires --apply

Standardisation is not substitution. It keeps the SAME LCSC code and relinks it
to EasyEDA's own curated symbol + footprint, replacing whatever an EAGLE or
Ultra Librarian import produced. Because the part is unchanged, the land pattern
is usually near-identical -- the buttons moved 2 mil -- so this is the fast,
low-risk way to clean up an imported board. Use partswap.py only when you
actually want a DIFFERENT part.

What Device Standardisation reliably breaks (measured on BOOT/RST 2026-07-20):
  * designator is blanked to `SW?` / `R?` on BOTH documents
  * schematic uniqueId is blanked -- PCB keeps its own, so the two come apart
  * schematic wires dangle whenever the new symbol is a different width
It does NOT break: PCB uniqueId, PCB pad nets, pad attachment.

`snapshot` before, `repair` after, and all three are handled mechanically.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, BridgeError, ensure_doc, ex, exj, health,
)

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))
SNAP = STATE / "board_snapshot.json"
CACHE = STATE / "official_footprints.json"
PARK = (-40000, 40000)
MIL = 39.3700787


def js(v) -> str:
    return json.dumps(v)


def docs() -> dict:
    cfg = STATE / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first")
    d = json.loads(cfg.read_text(encoding="utf-8"))
    if not d.get("sch") or not d.get("pcb"):
        raise SystemExit(f"{cfg} needs both 'sch' and 'pcb' uuids")
    return d


# --------------------------------------------------------------------------
# snapshot
# --------------------------------------------------------------------------

SCH_ALL = """
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c) continue;
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  out.push({id:id, des:c.designator||'', uid:c.uniqueId||'',
            lcsc:c.supplierId||'', x:c.x, y:c.y, rot:c.rotation,
            sym:(c.symbol||{}).name||'', fp:(c.footprint||{}).name||'',
            mfr:c.manufacturer||'', mfrId:c.manufacturerId||'',
            pins:(pins||[]).map(p=>[String(p.pinNumber), p.pinName||'', p.x, p.y])});
}
return JSON.stringify(out);
"""

WIRES = """
const ids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (!w || !Array.isArray(w.line)) continue;
  for (let i=0;i+1<w.line.length;i+=2)
    out.push([Math.round(w.line[i]), Math.round(w.line[i+1]), w.net||'']);
}
return JSON.stringify(out);
"""

PCB_ALL = """
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c) continue;
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  out.push({id:id, des:c.designator||'', uid:c.uniqueId||'',
            lcsc:c.supplierId||'', x:c.x, y:c.y, rot:c.rotation, layer:c.layer,
            fp:(c.footprint||{}).name||'', fpLib:(c.footprint||{}).libraryUuid||'',
            mfr:c.manufacturer||'', mfrId:c.manufacturerId||'',
            pads:(pads||[]).map(p=>[String(p.padNumber), p.net||'',
                                    Math.round(p.x*100)/100,
                                    Math.round(p.y*100)/100])});
}
return JSON.stringify(out);
"""


def cmd_snapshot(args) -> None:
    d = docs()
    ensure_doc(d["sch"], DOC_SCH, "schematic")
    sch = exj(SCH_ALL, timeout=300)
    wires = exj(WIRES, timeout=300)
    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    pcb = exj(PCB_ALL, timeout=400)

    # anchor -> net, so `repair --wires` can tell where a pin's wire should be
    anchors = {}
    for c in sch:
        for num, name, px, py in c["pins"]:
            nets = {w[2] for w in wires
                    if abs(w[0] - px) < 1 and abs(w[1] - py) < 1 and w[2]}
            if len(nets) == 1:
                anchors[f"{px},{py}"] = nets.pop()

    STATE.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(json.dumps(
        {"sch": sch, "pcb": pcb, "anchors": anchors}, indent=2,
        ensure_ascii=False), encoding="utf-8")

    named = [c for c in pcb if c["des"] and "?" not in c["des"]]
    print(f"snapshot -> {SNAP}")
    print(f"  schematic {len(sch)} components, {len(anchors)} wired pin anchors")
    print(f"  pcb       {len(pcb)} components, {len(named)} with a real designator")
    # Net flags / power symbols legitimately carry no uniqueId and no LCSC code
    # -- only a real BOM part missing one means the sch<->PCB link is broken.
    nouid = [c["des"] for c in sch if not c["uid"] and c["lcsc"]]
    if nouid:
        print(f"  !! {len(nouid)} BOM component(s) have no uniqueId "
              f"(sch<->PCB link broken): {', '.join(nouid[:10])}")
    flags = sum(1 for c in sch if not c["uid"] and not c["lcsc"])
    print(f"  ({flags} net flags / power symbols have no uniqueId, which is normal)")
    print("\nNow run Device Standardisation in EasyEDA, then:")
    print("  standardize.py repair --wires --apply")


# --------------------------------------------------------------------------
# survey
# --------------------------------------------------------------------------

def cmd_survey(args) -> None:
    """Which parts sit on a footprint different from the official one?

    Two cheaper detectors were tried and BOTH give wrong answers, so don't:
      * otherProperty.FootprintName -- null for many devices (false negatives)
      * footprint.libraryUuid -- always the project uuid, because
        standardisation COPIES the official footprint into your project
    The only correct method is to place the official device and read the
    footprint name off it. Results are cached, so re-runs are instant.
    """
    d = docs()
    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    placed = exj(PCB_ALL, timeout=400)
    codes = sorted({c["lcsc"] for c in placed if c["lcsc"]})

    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = [c for c in codes if c not in cache] if not args.refresh else codes
    print(f"{len(placed)} components, {len(codes)} distinct codes; "
          f"{len(todo)} to look up ({len(codes) - len(todo)} cached)")

    for i, code in enumerate(todo, 1):
        # One unplaceable device must not abort the sweep -- some library
        # entries throw inside create() ("Cannot read properties of null
        # (reading 'attrsMap')"). Catch per device and record the failure.
        try:
            r = exj("""
            const d = await eda.lib_Device.getByLcscIds([%s]);
            if (!d || !d.length) return JSON.stringify({miss:true});
            const dev = d[0];
            let c = null;
            try {
              c = await eda.pcb_PrimitiveComponent.create(
                  {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, 1, %d, %d, 0, false);
            } catch (e) {
              return JSON.stringify({miss:true, reason:'create threw: '+e.message});
            }
            if (!c) return JSON.stringify({miss:true, reason:'create returned nothing'});
            let outp = [];
            try {
              const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
              outp = (pads||[]).map(p=>[String(p.padNumber),
                  Math.round((p.x-(%d))*100)/100, Math.round((p.y-(%d))*100)/100]);
            } catch (e) { /* keep the footprint name even if pads fail */ }
            try { await eda.pcb_PrimitiveComponent.delete(c.primitiveId); } catch (e) {}
            const op = dev.otherProperty||{};
            return JSON.stringify({fp:(c.footprint||{}).name||'', pads:outp,
                                   cls:op['JLCPCB Part Class']||'',
                                   mfrId:dev.manufacturerId||''});
            """ % (js(code), PARK[0], PARK[1], PARK[0], PARK[1]), timeout=150)
        except BridgeError as e:
            r = {"miss": True, "reason": str(e)[:160]}
            print(f"  {code}: {r['reason']}")
        cache[code] = r
        if i % 5 == 0 or i == len(todo):
            print(f"  ...{i}/{len(todo)}")
        STATE.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache, indent=2, ensure_ascii=False),
                         encoding="utf-8")

    diff, miss = [], []
    for c in placed:
        if not c["lcsc"]:
            continue
        off = cache.get(c["lcsc"]) or {}
        if off.get("miss"):
            miss.append((c["des"], c["lcsc"]))
            continue
        if off.get("fp") and off["fp"] != c["fp"]:
            diff.append((c["des"], c["lcsc"], c["fp"], off["fp"],
                         off.get("cls", ""), len(c["pads"]), len(off.get("pads") or [])))

    print(f"\n=== {len(diff)} component(s) would change footprint ===")
    if diff:
        print("%-8s %-11s %-26s -> %-26s %-6s pads" % (
            "des", "lcsc", "placed", "official", "class"))
        print("-" * 92)
        for des, code, fp, offfp, cls, np_, no in sorted(diff):
            flag = "" if np_ == no else f"  !! {np_}->{no} pads"
            print("%-8s %-11s %-26s -> %-26s %-6s %d%s" % (
                des, code, fp[:25], offfp[:25], (cls or "?")[:6], np_, flag))
    if miss:
        print(f"\nno library device: {len(miss)}  "
              f"{', '.join(f'{d}({c})' for d, c in miss[:10])}")
    print(f"\ncache: {CACHE}")


# --------------------------------------------------------------------------
# preflight -- predict what standardising ONE part will do, before doing it
# --------------------------------------------------------------------------

# (label, mirror-x, rotation in degrees CCW)
TRANSFORMS = [(f"rot{r}{'+mirror' if m else ''}", m, r)
              for m in (False, True) for r in (0, 90, 180, 270)]


def apply_tf(x: float, y: float, mirror: bool, rot: int) -> tuple:
    if mirror:
        x = -x
    for _ in range(rot // 90):
        x, y = -y, x
    return x, y


def best_fit(placed: dict, official: dict) -> tuple:
    """Find the transform+translation that best maps official pins onto placed.

    Both dicts are {number: (x, y)} in coordinates local to the component
    origin. Returns (label, dx, dy, max_residual, per_pin_residual).
    """
    common = sorted(set(placed) & set(official))
    if not common:
        return ("none", 0.0, 0.0, float("inf"), {})
    best = None
    for label, mirror, rot in TRANSFORMS:
        tf = {n: apply_tf(*official[n], mirror, rot) for n in common}
        dx = sum(placed[n][0] - tf[n][0] for n in common) / len(common)
        dy = sum(placed[n][1] - tf[n][1] for n in common) / len(common)
        res = {n: math.hypot(placed[n][0] - tf[n][0] - dx,
                             placed[n][1] - tf[n][1] - dy) for n in common}
        worst = max(res.values())
        if best is None or worst < best[3]:
            best = (label, dx, dy, worst, res)
    return best


def nearest_fit(placed: dict, official: dict) -> tuple:
    """Compare two footprints that share NO pad numbers, by geometry alone.

    Renumbering is the norm when a vendor merges pads: an EAGLE part with
    P$1..P$9 becomes 1..5 because four drain fingers and the exposed pad are
    drawn as one land. best_fit() matches by name and so returns inf for
    these -- which used to print alongside "traces will still meet", the same
    false-pass shape that has bitten this project twice.

    Measured OFFICIAL -> PLACED, i.e. "does each new pad centre sit on an old
    pad?". The other direction is meaningless under merging: four old drain
    fingers and an exposed pad all collapse onto one new land, so most of
    them are necessarily far from its centre no matter how well the copper
    lines up. Residuals are therefore keyed by OFFICIAL pad number.

    Advisory only -- centres, not outlines. It answers "is this the same land
    pattern, renumbered?", never "every trace still meets".
    """
    if not placed or not official:
        return ("none", 0.0, 0.0, float("inf"), {})
    best = None
    for label, mirror, rot in TRANSFORMS:
        tf = {n: apply_tf(x, y, mirror, rot) for n, (x, y) in official.items()}
        # Centroid alignment is wrong here: merging fingers and an exposed pad
        # into one land drags the official centroid a long way. Every sensible
        # alignment puts SOME new pad on SOME old pad, so try each of those
        # |placed| x |official| translations and keep the best.
        for px, py in placed.values():
            for ox, oy in tf.values():
                dx, dy = px - ox, py - oy
                res = {n: min(math.hypot(qx - (sx + dx), qy - (sy + dy))
                              for qx, qy in placed.values())
                       for n, (sx, sy) in tf.items()}
                score = sum(v * v for v in res.values())
                if best is None or score < best[0]:
                    best = (score, label, dx, dy, max(res.values()), res)
    return best[1:]


PCB_ONE = """
const want = %s;
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || c.designator !== want) continue;
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  return JSON.stringify({id:id, des:c.designator, uid:c.uniqueId||'',
    lcsc:c.supplierId||'', x:c.x, y:c.y, rot:c.rotation, layer:c.layer,
    fp:(c.footprint||{}).name||'',
    pads:(pads||[]).map(p=>[String(p.padNumber), p.net||'',
        Math.round((p.x-c.x)*1000)/1000, Math.round((p.y-c.y)*1000)/1000])});
}
return JSON.stringify(null);
"""

SCH_ONE = """
const want = %s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c || c.designator !== want) continue;
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  return JSON.stringify({id:id, des:c.designator, uid:c.uniqueId||'',
    lcsc:c.supplierId||'', x:c.x, y:c.y, rot:c.rotation,
    sym:(c.symbol||{}).name||'',
    pins:(pins||[]).map(p=>[String(p.pinNumber), p.pinName||'',
        Math.round(p.x-c.x), Math.round(p.y-c.y)])});
}
return JSON.stringify(null);
"""

OFFICIAL_SYM = """
const d = await eda.lib_Device.getByLcscIds([%s]);
if (!d || !d.length) return JSON.stringify({miss:true});
const dev = d[0];
const c = await eda.sch_PrimitiveComponent.create(
    {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, %d, %d,
    undefined, 0, false, false, false);
if (!c) return JSON.stringify({miss:true, reason:'sch create returned nothing'});
const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
const outp = (pins||[]).map(p=>[String(p.pinNumber), p.pinName||'',
    Math.round(p.x-(%d)), Math.round(p.y-(%d))]);
try { await eda.sch_PrimitiveComponent.delete(c.primitiveId); } catch (e) {}
return JSON.stringify({sym:(c.symbol||{}).name||'', pins:outp});
"""


def cmd_preflight(args) -> None:
    d = docs()
    des = args.designator

    # ---- PCB side -------------------------------------------------------
    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    cur = exj(PCB_ONE % js(des), timeout=120)
    if not cur:
        raise SystemExit(f"no PCB component with designator {des!r}")
    code = cur["lcsc"]
    if not code:
        raise SystemExit(f"{des} has no LCSC code -- nothing to standardise to")

    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    off = cache.get(code) or {}
    if not off.get("pads"):
        raise SystemExit(f"{code} not in the footprint cache; run `survey` first")

    print(f"=== {des}  {code}  ({off.get('mfrId') or '?'}, {off.get('cls') or '?'}) ===")
    print(f"footprint  {cur['fp']}  ->  {off['fp']}")
    print(f"pads       {len(cur['pads'])}  ->  {len(off['pads'])}", end="")
    if len(cur["pads"]) != len(off["pads"]):
        print("   !! PAD COUNT CHANGES -- connections will be dropped")
    else:
        print()

    cur_p = {p[0]: (p[2], p[3]) for p in cur["pads"]}
    off_p = {p[0]: (p[1], p[2]) for p in off["pads"]}
    only_cur = sorted(set(cur_p) - set(off_p))
    only_off = sorted(set(off_p) - set(cur_p))
    if only_cur:
        print(f"  !! pads that disappear: {', '.join(only_cur)}")
    if only_off:
        print(f"  !! pads that appear:    {', '.join(only_off)}")

    by_name = bool(set(cur_p) & set(off_p))
    if by_name:
        label, dx, dy, worst, res = best_fit(cur_p, off_p)
        print(f"\nfootprint fit: {label}, "
              f"best translation ({dx:.3f}, {dy:.3f}) mil")
    else:
        label, dx, dy, worst, res = nearest_fit(cur_p, off_p)
        print("\nfootprint fit: pad numbering is completely different, so "
              "there is nothing to")
        print("  match by name. Comparing GEOMETRY instead: how far is each "
              "NEW pad centre")
        print("  from the nearest OLD pad centre? Advisory -- centres, not "
              "outlines.")
        print(f"  {label}, translation ({dx:.3f}, {dy:.3f}) mil")
    print(f"  worst pad displacement {worst:.3f} mil ({worst / MIL:.4f} mm)")
    moved = sorted(((v, k) for k, v in res.items() if v > args.tol),
                   reverse=True)
    if moved:
        what = "pad(s) move" if by_name else "new pad(s) land"
        print(f"  {len(moved)} {what} more than {args.tol} mil away:")
        for v, k in moved[:12]:
            # In the geometric case `k` names an OFFICIAL pad, which by
            # definition has no net on the placed part -- don't pretend to
            # look one up.
            net = (next((p[1] for p in cur["pads"] if p[0] == k), "")
                   if by_name else "")
            tail = f"   net {net or '(none)'}" if by_name else ""
            print(f"    pad {k:<5} {v:8.3f} mil{tail}")
        if len(moved) > 12:
            print(f"    ... and {len(moved) - 12} more")
    elif not res:
        # Never reassure about a comparison that did not happen -- an empty
        # residual set is a failure to measure, not a clean result.
        print("  !! nothing was compared. This is a MEASUREMENT FAILURE, "
              "not a pass.")
    elif by_name:
        print(f"  every pad lands within {args.tol} mil -- "
              "traces will still meet")
    else:
        print(f"  every new pad centre is within {args.tol} mil of an old "
              "pad centre: same")
        print("  land pattern, renumbered. Confirm by eye before trusting "
              "it.")

    # ---- schematic side -------------------------------------------------
    ensure_doc(d["sch"], DOC_SCH, "schematic")
    scur = exj(SCH_ONE % js(des), timeout=120)
    if not scur:
        print(f"\n!! no SCHEMATIC component with designator {des!r}")
        return
    wires = exj(WIRES, timeout=300)
    osym = exj(OFFICIAL_SYM % (js(code), PARK[0], PARK[1], PARK[0], PARK[1]),
               timeout=150)
    if osym.get("miss"):
        print(f"\n!! could not place the official symbol: {osym.get('reason', '')}")
        return

    print(f"\nsymbol     {scur['sym']}  ->  {osym['sym']}")
    scur_p = {p[0]: (p[2], p[3]) for p in scur["pins"]}
    soff_p = {p[0]: (p[2], p[3]) for p in osym["pins"]}
    slabel, sdx, sdy, sworst, sres = best_fit(scur_p, soff_p)
    print(f"symbol fit: {slabel}, translation ({sdx:.0f}, {sdy:.0f})")

    def wired_net(ax, ay):
        nets = {w[2] for w in wires
                if abs(w[0] - ax) < 1 and abs(w[1] - ay) < 1 and w[2]}
        return nets.pop() if len(nets) == 1 else None

    wired, dangle = 0, []
    for num, (lx, ly) in scur_p.items():
        net = wired_net(scur["x"] + lx, scur["y"] + ly)
        if not net:
            continue
        wired += 1
        if sres.get(num, float("inf")) > 1:
            dangle.append((num, net, sres.get(num, float("inf"))))
    print(f"\n{wired} pin(s) carry a wire; {len(dangle)} would be left dangling "
          f"by the new symbol")
    for num, net, v in sorted(dangle, key=lambda z: -z[2])[:15]:
        name = next((p[1] for p in scur["pins"] if p[0] == num), "")
        print(f"    pin {num:<5} {name[:16]:<16} moves {v:8.0f}   net {net}")
    if len(dangle) > 15:
        print(f"    ... and {len(dangle) - 15} more")

    print("\n--- verdict ---")
    if len(cur["pads"]) != len(off["pads"]) or only_cur:
        print("  STOP: pad count changes. Standardising will silently drop nets.")
    elif worst > args.tol:
        print(f"  CAUTION: {len(moved)} pad(s) shift; traces may need rework.")
    else:
        print("  PCB side is safe -- pads land where they already are.")
    if dangle:
        print(f"  {len(dangle)} wire(s) will dangle -- `repair --wires --apply` "
              f"reconnects them by pin number.")
    else:
        print("  Schematic side is safe -- no wire moves.")
    print("\n  1. standardize.py snapshot")
    print("  2. Device Standardisation in EasyEDA (this part only)")
    print("  3. standardize.py repair --wires --apply")


# --------------------------------------------------------------------------
# repair
# --------------------------------------------------------------------------

def cmd_repair(args) -> None:
    if not SNAP.exists():
        raise SystemExit(f"no {SNAP}; run `standardize.py snapshot` BEFORE "
                         f"standardising")
    snap = json.loads(SNAP.read_text(encoding="utf-8"))
    d = docs()

    # match old->new by uniqueId where possible, else by position
    old_pcb = {c["uid"]: c for c in snap["pcb"] if c["uid"]}
    old_sch_pos = {(c["x"], c["y"]): c for c in snap["sch"]}

    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    pcb = exj(PCB_ALL, timeout=400)
    ensure_doc(d["sch"], DOC_SCH, "schematic")
    sch = exj(SCH_ALL, timeout=300)

    fixes = []
    for c in pcb:
        o = old_pcb.get(c["uid"])
        if not o:
            continue
        if c["des"] != o["des"]:
            fixes.append(("pcb", c["id"], o["des"], o["uid"], o["lcsc"],
                          f"designator {c['des']} -> {o['des']}"))
    for c in sch:
        o = old_sch_pos.get((c["x"], c["y"]))
        if not o:
            continue
        need = []
        if c["des"] != o["des"]:
            need.append(f"designator {c['des']} -> {o['des']}")
        if c["uid"] != o["uid"]:
            need.append(f"uniqueId {c['uid'] or 'EMPTY'} -> {o['uid']}")
        if need:
            fixes.append(("sch", c["id"], o["des"], o["uid"], o["lcsc"],
                          "; ".join(need)))

    print(f"identity fixes needed: {len(fixes)}")
    for doc, pid, des, uid, lcsc, what in fixes:
        print(f"  {doc:<4} {pid:<12} {des:<8} {what}")

    # dangling pins
    dangling = []
    if args.wires:
        wires = exj(WIRES, timeout=300)
        for c in sch:
            for num, name, px, py in c["pins"]:
                live = {w[2] for w in wires
                        if abs(w[0] - px) < 1 and abs(w[1] - py) < 1 and w[2]}
                if live:
                    continue
                want = snap["anchors"].get(f"{px},{py}")
                near = [(k, v) for k, v in snap["anchors"].items()
                        if abs(float(k.split(",")[1]) - py) < 1
                        and abs(float(k.split(",")[0]) - px) <= 60]
                if want:
                    dangling.append((c["des"], num, px, py, px, py, want))
                elif len(near) == 1:
                    k, v = near[0]
                    ax, ay = (float(t) for t in k.split(","))
                    dangling.append((c["des"], num, px, py, ax, ay, v))
        print(f"\ndangling pins with a known target: {len(dangling)}")
        for des, num, px, py, ax, ay, net in dangling:
            print(f"  {des:<8} pin {num:<6} ({px},{py}) -> ({ax},{ay})  net {net}")

    if not args.apply:
        print("\nDRY RUN -- pass --apply to write")
        return

    if fixes:
        by_doc = {"sch": [], "pcb": []}
        for doc, pid, des, uid, lcsc, _ in fixes:
            by_doc[doc].append({"id": pid, "des": des, "uid": uid, "lcsc": lcsc})
        for doc, items in by_doc.items():
            if not items:
                continue
            ensure_doc(d[doc], DOC_SCH if doc == "sch" else DOC_PCB, doc)
            api = "sch_PrimitiveComponent" if doc == "sch" else "pcb_PrimitiveComponent"
            r = exj("""
            const items = %s, API = '%s';
            const out = [];
            for (const it of items) {
              // supplierId must be passed explicitly or schematic modify()
              // silently replaces it with subPartName
              await eda[API].modify(it.id, {designator: it.des, uniqueId: it.uid,
                  supplier: 'LCSC', supplierId: it.lcsc});
              const a = await eda[API].get(it.id);
              out.push([it.id, a.designator, a.uniqueId||'EMPTY', a.supplierId||'']);
            }
            return JSON.stringify(out);
            """ % (json.dumps(items), api), timeout=300)
            print(f"\n{doc} repaired:")
            for row in r:
                print("  ", row)

    if args.wires and dangling:
        ensure_doc(d["sch"], DOC_SCH, "schematic")
        links = [{"a": [px, py], "b": [ax, ay], "net": net}
                 for des, num, px, py, ax, ay, net in dangling
                 if (px, py) != (ax, ay)]
        if links:
            r = exj("""
            const L = %s; const out = [];
            for (const l of L) {
              const w = await eda.sch_PrimitiveWire.create(
                  [l.a[0], l.a[1], l.b[0], l.b[1]], l.net);
              out.push([l.net, w ? w.primitiveId : null]);
            }
            return JSON.stringify(out);
            """ % json.dumps(links), timeout=300)
            print("\nwires drawn:")
            for row in r:
                print("  ", row)
        else:
            print("\nno wire stubs needed (pins already sit on their anchors)")

    print("\nNothing is saved. Review, then Ctrl+S.")


def main() -> None:
    ap = argparse.ArgumentParser(prog="standardize")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("snapshot", help="record identity + connectivity BEFORE standardising")
    c = sub.add_parser("survey", help="which parts have a better official footprint")
    c.add_argument("--refresh", action="store_true", help="ignore the cache")
    c = sub.add_parser("preflight", help="predict what standardising ONE part will do")
    c.add_argument("designator")
    c.add_argument("--tol", type=float, default=1.0,
                   help="pad displacement in mil that counts as a move")
    c = sub.add_parser("repair", help="restore what standardisation blanked")
    c.add_argument("--wires", action="store_true", help="also reconnect dangling pins")
    c.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    try:
        if not health().get("edaConnected"):
            raise SystemExit("bridge up but EasyEDA not connected")
    except SystemExit:
        raise
    except Exception as e:
        raise SystemExit(f"cannot reach the bridge: {e}")

    {"snapshot": cmd_snapshot, "survey": cmd_survey, "preflight": cmd_preflight,
     "repair": cmd_repair}[args.cmd](args)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        main()
    except BridgeError as e:
        raise SystemExit(f"bridge error: {e}")
