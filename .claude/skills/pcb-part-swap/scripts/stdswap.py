"""Standardise one component on BOTH documents and rebuild its schematic I/O.

Device Standardisation keeps the LCSC code and swaps in the vendor's curated
symbol + footprint. For a small part the symbol is near-identical and the wires
survive. For a big IC the official symbol is regrouped by FUNCTION, so every
connection has to be rebuilt -- which is what this does.

The rebuild is uniform: every connected pin gets a short outward stub ending in
a netport carrying that pin's net. Netports are the only label primitive whose
creation API actually works here (createNetFlag and create()-from-project-uuid
both hang the bridge), so power pins become ports too.

  python stdswap.py plan  U1        # compute + print, writes nothing
  python stdswap.py apply U1        # execute

Mapping is by PIN NUMBER, which is safe here and only here: standardisation
keeps the same LCSC part, so pin 7 means the same thing on both symbols. For a
different part you must map by FUNCTION -- use partswap.py.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import padland  # noqa: E402  -- re-seats the new footprint onto the old pads
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, ensure_doc, exj, project_docs, state_dir,
)

_D = project_docs()
SCH, PCB = _D["sch"], _D["pcb"]
STATE = state_dir()
PARK = (-40000, 40000)
STUB = 10          # length of the stub between pin and netport
MIL = 39.3700787

# pins the PCB says are connected but the schematic has lost. Rebuilding is the
# chance to put them right; each needs an explicit decision, never a guess.
# Keyed by DESIGNATOR first: a bare {"19": "GND"} would quietly ground pin 19
# of every part that has one. Pin numbers are only meaningful per component.
FORCE_NET = {
    "U1": {"19": "GND"},    # TESTEN must be grounded (RP2040 datasheet)
}


def js(v):
    return json.dumps(v)


def load_io(des):
    p = STATE / ("io_%s.json" % des)
    if not p.exists():
        raise SystemExit("run iocapture.py %s first" % des)
    return json.loads(p.read_text(encoding="utf-8"))


def official_symbol(code):
    """Pin layout of the vendor's symbol, local to the symbol origin."""
    return exj("""
    const d = await eda.lib_Device.getByLcscIds([%s]);
    if (!d || !d.length) return JSON.stringify({miss:true});
    const dev = d[0];
    const c = await eda.sch_PrimitiveComponent.create(
        {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, %d, %d,
        undefined, 0, false, false, false);
    if (!c) return JSON.stringify({miss:true});
    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
    const outp = (pins||[]).map(p=>[String(p.pinNumber), p.pinName||'',
        Math.round(p.x-(%d)), Math.round(p.y-(%d)), Math.round(p.rotation)]);
    try { await eda.sch_PrimitiveComponent.delete(c.primitiveId); } catch (e) {}
    return JSON.stringify({sym:(c.symbol||{}).name||'', pins:outp,
                           lib:dev.libraryUuid, uuid:dev.uuid,
                           mfr:dev.manufacturer||'', mfrId:dev.manufacturerId||''});
    """ % (js(code), PARK[0], PARK[1], PARK[0], PARK[1]), timeout=150)


def sides(pins):
    """Which edge of the symbol each pin sits on, from its local position.

    Indexed by POSITION in `pins`, never by pin number: when a vendor merges
    pads, several symbol pins legitimately share one number (the WSD3066's
    four drain pins are all '5'), and keying by number silently collapses them
    into one.
    """
    xs = [p[2] for p in pins]
    ys = [p[3] for p in pins]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    out = []
    for num, name, lx, ly, rot in pins:
        if lx == x0:
            out.append("left")
        elif lx == x1:
            out.append("right")
        elif ly == y1:
            out.append("top")
        elif ly == y0:
            out.append("bottom")
        else:                       # interior pin -- nearest edge wins
            d = {"left": lx - x0, "right": x1 - lx,
                 "bottom": ly - y0, "top": y1 - ly}
            out.append(min(d, key=d.get))
    return out


def map_nets(old, opins):
    """Net for each OFFICIAL symbol pin, as lists aligned with `opins`.

    Standardisation keeps the LCSC code, so pin NUMBER is normally a safe key
    -- pin 7 means the same thing on both symbols. It is not always safe: an
    EAGLE import numbers the same part 'P$4' where the vendor says '4', and
    gangs pads into pins like 'P$5*5' (P$5..P$9). Those two numberings share
    nothing, so a number match maps nothing and every net is silently lost.

    When the numbers do not overlap AT ALL, fall back to matching pin NAME --
    the function -- which is the one thing both symbols agree on. Returns
    (nets, sources, how); `sources[i]` is the old pin the net came from.
    """
    def net_of(p):
        return p["nets"][0] if p["nets"] else ""

    if set(old) & {p[0] for p in opins}:
        nets = [net_of(old[p[0]]) if p[0] in old else "" for p in opins]
        srcs = [p[0] if p[0] in old else "" for p in opins]
        return nets, srcs, "number"

    # Name match. Only names that resolve to exactly one net are usable; two
    # old pins sharing a name but carrying different nets is ambiguous and
    # must stop the run rather than pick one.
    byname, clash = {}, set()
    for num, p in old.items():
        nm = (p.get("name") or "").strip().upper()
        net = net_of(p)
        if not nm or not net:
            continue
        if nm in byname and byname[nm][1] != net:
            clash.add(nm)
        byname.setdefault(nm, (num, net))
    if clash:
        raise SystemExit(
            "cannot map by name: %s carry more than one net each. Map these "
            "by hand." % ", ".join(sorted(clash)))
    nets, srcs = [], []
    for p in opins:
        hit = byname.get((p[1] or "").strip().upper())
        nets.append(hit[1] if hit else "")
        srcs.append(hit[0] if hit else "")
    return nets, srcs, "name"


# stub direction and the rotation a netport needs so its text points outward
OUTWARD = {"left": (-1, 0, 180), "right": (1, 0, 0),
           "top": (0, 1, 90), "bottom": (0, -1, 270)}


def build_plan(des):
    io = load_io(des)
    code = io["comp"]["lcsc"]
    osym = official_symbol(code)
    if osym.get("miss"):
        raise SystemExit("no library device for %s" % code)
    forced = FORCE_NET.get(des, {})

    old = {p["num"]: p for p in io["pins"]}
    side = sides(osym["pins"])
    nets, srcs, how = map_nets(old, osym["pins"])

    # The official symbol is 400 units tall against the old one's 280, so the
    # old footprint on the sheet is not necessarily big enough. Start from the
    # old centre; fit_origin() moves it if that collides.
    oldxs = [p["x"] for p in io["pins"]]
    oldys = [p["y"] for p in io["pins"]]
    cx = round((min(oldxs) + max(oldxs)) / 2 / 10) * 10
    cy = round((min(oldys) + max(oldys)) / 2 / 10) * 10

    # Iterate the OFFICIAL pins, not the old ones: a merged pad means several
    # official pins share a number, and each still needs its own stub + port.
    ports = []
    for i, (num, name, lx, ly, prot) in enumerate(osym["pins"]):
        net = forced.get(num, nets[i])
        if not net:
            continue
        sd = side[i]
        dx, dy, protation = OUTWARD[sd]
        px, py = cx + lx, cy + ly
        ports.append({"num": num, "name": name, "net": net, "side": sd,
                      "pin": [px, py],
                      "port": [px + dx * STUB, py + dy * STUB],
                      "rot": protation, "from": srcs[i],
                      "was": nets[i]})

    # Losing a net entirely is the failure this whole tool exists to prevent,
    # so check it here rather than trusting the mapping.
    had = {p["nets"][0] for p in io["pins"] if p["nets"]}
    got = {p["net"] for p in ports}
    lost = had - got
    if lost:
        raise SystemExit(
            "mapping by %s dropped %d net(s): %s. Refusing to continue."
            % (how, len(lost), ", ".join(sorted(lost))))

    # everything to remove: U1's stub wires, and the ports/flags they fed
    wire_ids, label_ids, keep_ends = set(), set(), []
    for num, p in old.items():
        for w in p["wires"]:
            wire_ids.add(w["id"])
        for e in p["ends"]:
            for o in e["on"]:
                if o["type"] in ("netport", "netflag"):
                    label_ids.add(o["id"])
                elif o["type"] == "part":
                    # A real component on the far end: keep its wire and cap
                    # the end the deleted symbol vacates -- which is the OLD
                    # PIN position, not `e["at"]` (that is the far component's
                    # own pin, and a port dropped there would sit on top of it).
                    keep_ends.append({"at": [p["x"], p["y"]],
                                      "net": p["nets"][0] if p["nets"] else "",
                                      "des": o["des"], "pin": o["pin"],
                                      "wire": [w["id"] for w in p["wires"]]})
    for k in keep_ends:                       # that wire must NOT be deleted
        for wid in k["wire"]:
            wire_ids.discard(wid)
    # A pin reached over two of the pin's wires lands here twice, and two
    # ports on one coordinate is a duplicate label, not a stronger connection.
    seen_caps, deduped = set(), []
    for k in keep_ends:
        key = (tuple(k["at"]), k["des"], k["pin"])
        if key in seen_caps:
            continue
        seen_caps.add(key)
        deduped.append(k)
    keep_ends = deduped

    # Labels stranded beside a pin by a degenerate wire never show up in `ends`
    # -- pin 19's GND flag is one, left behind when the EAGLE import collapsed
    # its wire to zero length. Sweep for them explicitly or they survive as
    # orphans sitting in the middle of the new symbol.
    orphans = exj("""
    const pts = %s, doomed = %s;
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const out = [];
    for (const id of ids) {
      if (doomed.indexOf(id) >= 0) continue;
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c || (c.componentType !== 'netflag' && c.componentType !== 'netport'))
        continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      for (const p of (ps||[])) for (const q of pts)
        if (Math.abs(p.x-q[0]) + Math.abs(p.y-q[1]) <= 15) {
          out.push([id, c.componentType, c.net||'', q[2]]); break;
        }
    }
    return JSON.stringify(out);
    """ % (js([[p["x"], p["y"], p["num"]] for p in io["pins"]]),
           js(sorted(label_ids))), timeout=300)
    for oid, otype, onet, pinnum in orphans:
        label_ids.add(oid)
    # sort key must survive non-numeric pin numbers ('P$4', 'A1', '+')
    def pinkey(n):
        return (0, int(n), "") if str(n).isdigit() else (1, 0, str(n))

    # Other components that reached their net THROUGH the wiring being torn
    # out. Capping the far end of a directly-attached wire is not enough: on
    # M1 the source pin's GND came from a netflag two wires away that also
    # served R30.1 and U6.3, and deleting it un-grounded both without a word.
    covered = {(k["des"], k["pin"]) for k in keep_ends}
    shares = []
    for p in io["pins"]:
        net = p["nets"][0] if p["nets"] else ""
        if not net:
            continue
        for s in p.get("shares", []):
            key = (s["des"], s["pin"])
            if key in covered:
                continue
            covered.add(key)
            shares.append({"at": s["at"], "net": net,
                           "des": s["des"], "pin": s["pin"]})

    unused = [n for n, p in old.items() if not p["nets"] and n not in forced]
    return {"des": des, "code": code, "io": io, "osym": osym, "mapped_by": how,
            "forced": forced, "shares": shares,
            "centre": [cx, cy], "ports": ports, "delete_wires": sorted(wire_ids),
            "delete_labels": sorted(label_ids), "cap_ends": keep_ends,
            "orphans": orphans, "unused": sorted(unused, key=pinkey)}


def fit_origin(pl):
    """Move the symbol origin until its ports clear every surviving component.

    Position is cosmetic -- ports connect by name -- but leaving a 400-unit
    symbol on top of the decoupling caps is not 'cleaned up'.
    """
    cx, cy = pl["centre"]
    lx = [p["port"][0] - cx for p in pl["ports"]]
    ly = [p["port"][1] - cy for p in pl["ports"]]
    w0, w1, h0, h1 = min(lx) - 25, max(lx) + 25, min(ly) - 25, max(ly) + 25

    doomed = set(pl["delete_labels"]) | {pl["io"]["comp"]["id"]}
    boxes = exj("""
    const doomed = %s;
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const out = [];
    for (const id of ids) {
      if (doomed.indexOf(id) >= 0) continue;
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c || c.componentType === 'sheet') continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      let x0=c.x, x1=c.x, y0=c.y, y1=c.y;
      for (const p of (ps||[])) {
        x0=Math.min(x0,p.x); x1=Math.max(x1,p.x);
        y0=Math.min(y0,p.y); y1=Math.max(y1,p.y);
      }
      out.push([Math.round(x0), Math.round(y0), Math.round(x1), Math.round(y1),
                c.designator||c.net||c.componentType]);
    }
    return JSON.stringify(out);
    """ % js(sorted(doomed)), timeout=300)

    def clear(ox, oy):
        bx0, bx1, by0, by1 = ox + w0, ox + w1, oy + h0, oy + h1
        for x0, y0, x1, y1, _ in boxes:
            if x0 <= bx1 and x1 >= bx0 and y0 <= by1 and y1 >= by0:
                return False
        return True

    if clear(cx, cy):
        print("\norigin (%d, %d) is clear -- keeping the old position" % (cx, cy))
        return cx, cy
    best = None
    for r in range(10, 1400, 10):            # spiral outward from the old spot
        for dx in range(-r, r + 1, 10):
            for dy in (-r, r):
                for ox, oy in ((cx + dx, cy + dy), (cx + dy, cy + dx)):
                    if clear(ox, oy):
                        d = abs(ox - cx) + abs(oy - cy)
                        if best is None or d < best[0]:
                            best = (d, ox, oy)
        if best:
            break
    if not best:
        print("\n!! no clear origin found within 1400 units")
        return cx, cy
    _, ox, oy = best
    print("\norigin moved (%d, %d) -> (%d, %d)  [%+d, %+d] to clear %d components"
          % (cx, cy, ox, oy, ox - cx, oy - cy, len(boxes)))
    return ox, oy


def reseat(pl, ox, oy):
    """Re-anchor the plan on a new origin."""
    cx, cy = pl["centre"]
    dx, dy = ox - cx, oy - cy
    for p in pl["ports"]:
        p["pin"] = [p["pin"][0] + dx, p["pin"][1] + dy]
        p["port"] = [p["port"][0] + dx, p["port"][1] + dy]
    pl["centre"] = [ox, oy]
    return pl


def print_plan(pl):
    io, oc = pl["io"], pl["io"]["comp"]
    print("=== %s  %s ===" % (pl["des"], pl["code"]))
    print("symbol  %s" % oc["sym"])
    print("     -> %s" % pl["osym"]["sym"])
    print("new symbol origin (%d, %d)   (old was %d, %d)" % (
        pl["centre"][0], pl["centre"][1], oc["x"], oc["y"]))
    xs = [p["port"][0] for p in pl["ports"]]
    ys = [p["port"][1] for p in pl["ports"]]
    print("new footprint on the sheet: x %d..%d, y %d..%d" % (
        min(xs), max(xs), min(ys), max(ys)))

    if pl["mapped_by"] == "name":
        print("\n!! old and new pin numbers share NOTHING, so nets were "
              "carried across by")
        print("   pin NAME (function). Check the 'from' column below reads "
              "the way you expect.")

    print("\n%-5s %-13s %-11s %-7s %-13s %s" % (
        "pin", "name", "net", "side", "port at", "note"))
    print("-" * 74)
    for p in pl["ports"]:
        note = ""
        if p["num"] in pl["forced"]:
            note = "FIXED: schematic had no net; PCB says %s" % p["net"]
        elif pl["mapped_by"] == "name":
            note = "from old pin %s" % (p["from"] or "?")
        elif p["was"] != p["net"]:
            note = "was %r" % p["was"]
        print("%-5s %-13s %-11s %-7s %-13s %s" % (
            p["num"], p["name"][:13], p["net"][:11], p["side"],
            "%d,%d" % tuple(p["port"]), note))

    if pl["shares"]:
        print("\n%d other pin(s) reached their net through the wiring being "
              "torn out and" % len(pl["shares"]))
        print("would be left floating -- each gets its own stub + port:")
        for s in pl["shares"]:
            print("    %-8s at (%d, %d)  keeps %s"
                  % ("%s.%s" % (s["des"], s["pin"]), s["at"][0], s["at"][1],
                     s["net"]))

    print("\nports to create : %d" % len(pl["ports"]))
    print("wires to delete : %d" % len(pl["delete_wires"]))
    print("labels to delete: %d" % len(pl["delete_labels"]))
    print("wire ends to cap with a port: %d %s" % (
        len(pl["cap_ends"]),
        [("%s.%s" % (k["des"], k["pin"]), k["net"]) for k in pl["cap_ends"]]))
    print("pins left unconnected (unused in this design): %s" % ", ".join(pl["unused"]))

    nets_before = {p["nets"][0] for p in io["pins"] if p["nets"]}
    nets_after = {p["net"] for p in pl["ports"]}
    lost = nets_before - nets_after
    print("\nnets on %s before: %d   after: %d   lost: %s" % (
        pl["des"], len(nets_before), len(nets_after), sorted(lost) or "none"))


def check_plan(pl):
    """Refuse to run on a plan that would collide or double-book a coordinate."""
    problems = []

    seen = {}
    for p in pl["ports"]:
        k = tuple(p["port"])
        if k in seen:
            problems.append("ports for pins %s and %s both land on %s"
                            % (seen[k], p["num"], list(k)))
        seen[k] = p["num"]

    # the new arrangement is taller than the old one; what is in the new area
    # that is NOT part of what we are about to delete?
    xs = [p["port"][0] for p in pl["ports"]]
    ys = [p["port"][1] for p in pl["ports"]]
    box = [min(xs) - 20, min(ys) - 20, max(xs) + 20, max(ys) + 20]
    doomed = set(pl["delete_labels"]) | {pl["io"]["comp"]["id"]}
    occupants = exj("""
    const B = %s, doomed = %s;
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const out = [];
    for (const id of ids) {
      if (doomed.indexOf(id) >= 0) continue;
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c || c.componentType === 'sheet') continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      let hit = (c.x>=B[0] && c.x<=B[2] && c.y>=B[1] && c.y<=B[3]);
      for (const p of (ps||[]))
        if (p.x>=B[0] && p.x<=B[2] && p.y>=B[1] && p.y<=B[3]) hit = true;
      if (hit) out.push([id, c.componentType, c.designator||c.net||'',
                         Math.round(c.x), Math.round(c.y)]);
    }
    return JSON.stringify(out);
    """ % (js(box), js(sorted(doomed))), timeout=300)

    print("\ncollision check over x %d..%d, y %d..%d"
          % (box[0], box[2], box[1], box[3]))
    if occupants:
        print("  %d thing(s) already occupy the new area:" % len(occupants))
        for o in occupants:
            print("    %-12s %-9s %-14s (%d, %d)" % tuple(o))
        problems.append("%d component(s) sit inside the new symbol's area"
                        % len(occupants))
    else:
        print("  clear -- nothing else is in the way")

    if problems:
        print("\n!! PLAN NOT SAFE TO APPLY:")
        for p in problems:
            print("   - %s" % p)
    return problems


def apply_plan(pl):
    des, io = pl["des"], pl["io"]
    oc = io["comp"]
    cx, cy = pl["centre"]

    # --- 1. tear down the old schematic I/O ------------------------------
    r = exj("""
    const wires = %s, labels = %s;
    let w = 0, l = 0; const err = [];
    for (const id of wires) {
      try { await eda.sch_PrimitiveWire.delete(id); w++; }
      catch (e) { err.push(['wire', id, String(e.message).slice(0,60)]); }
    }
    for (const id of labels) {
      try { await eda.sch_PrimitiveComponent.delete(id); l++; }
      catch (e) { err.push(['label', id, String(e.message).slice(0,60)]); }
    }
    return JSON.stringify({wires:w, labels:l, err:err});
    """ % (js(pl["delete_wires"]), js(pl["delete_labels"])), timeout=300)
    print("deleted %d wires, %d labels" % (r["wires"], r["labels"]))
    for e in r["err"]:
        print("   !! %s" % (e,))

    # --- 2. replace the symbol, restoring identity -----------------------
    r = exj("""
    const old = %s, O = %s;
    try { await eda.sch_PrimitiveComponent.delete(old.id); }
    catch (e) { return JSON.stringify({err:'delete old symbol: '+e.message}); }
    const d = await eda.lib_Device.getByLcscIds([%s]);
    if (!d || !d.length) return JSON.stringify({err:'device vanished'});
    const dev = d[0];
    const c = await eda.sch_PrimitiveComponent.create(
        {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, %d, %d,
        undefined, 0, false, old.addIntoBom !== false, old.addIntoPcb !== false);
    if (!c) return JSON.stringify({err:'create returned nothing'});
    // supplierId must be passed explicitly or modify() overwrites it with
    // subPartName; uniqueId is the schematic<->PCB link and is not a create arg
    await eda.sch_PrimitiveComponent.modify(c.primitiveId, {
        designator: old.des, uniqueId: old.uid,
        supplier: 'LCSC', supplierId: old.lcsc,
        manufacturer: old.mfr || undefined,
        manufacturerId: old.mfrId || undefined});
    const g = await eda.sch_PrimitiveComponent.get(c.primitiveId);
    return JSON.stringify({id:c.primitiveId, des:g.designator,
        uid:g.uniqueId||'EMPTY', lcsc:g.supplierId||'',
        sym:(g.symbol||{}).name||'', x:g.x, y:g.y});
    """ % (js({"id": oc["id"], "des": des, "uid": oc["uid"], "lcsc": oc["lcsc"],
               "mfr": oc.get("mfr", ""), "mfrId": oc.get("mfrId", ""),
               "addIntoBom": oc.get("addIntoBom"),
               "addIntoPcb": oc.get("addIntoPcb")}),
           js(pl["osym"]), js(oc["lcsc"]), cx, cy), timeout=200)
    if r.get("err"):
        raise SystemExit("SYMBOL SWAP FAILED: %s" % r["err"])
    print("new symbol %s  designator=%s uniqueId=%s lcsc=%s at (%s,%s)"
          % (r["sym"], r["des"], r["uid"], r["lcsc"], r["x"], r["y"]))

    # --- 3. stubs + netports, in batches the 30 s bridge can finish ------
    jobs = [{"a": p["pin"], "b": p["port"], "net": p["net"], "rot": p["rot"],
             "num": p["num"]} for p in pl["ports"]]
    jobs += [{"a": k["at"], "b": k["at"], "net": k["net"], "rot": 0,
              "num": "cap:%s.%s" % (k["des"], k["pin"])} for k in pl["cap_ends"]]
    jobs += resolve_shares(pl)
    made, fails = 0, []
    for i in range(0, len(jobs), 12):
        chunk = jobs[i:i + 12]
        r = exj("""
        const J = %s; const out = [];
        for (const j of J) {
          try {
            if (j.a[0] !== j.b[0] || j.a[1] !== j.b[1])
              await eda.sch_PrimitiveWire.create([j.a[0], j.a[1], j.b[0], j.b[1]], j.net);
            const p = await eda.sch_PrimitiveComponent.createNetPort(
                'BI', j.net, j.b[0], j.b[1], j.rot, false);
            out.push([j.num, p ? 'ok' : 'PORT RETURNED NOTHING']);
          } catch (e) { out.push([j.num, 'THREW: ' + String(e.message).slice(0,70)]); }
        }
        return JSON.stringify(out);
        """ % js(chunk), timeout=200)
        for num, status in r:
            if status == "ok":
                made += 1
            else:
                fails.append((num, status))
        print("  ports %d/%d" % (min(i + 12, len(jobs)), len(jobs)))
    print("created %d/%d stubs+ports" % (made, len(jobs)))
    for f in fails:
        print("   !! %s" % (f,))
    return not fails


def resolve_shares(pl):
    """A stub + port for every pin that lost its net when the wiring went.

    The port cannot go ON the pin -- it would sit on top of it -- so stub one
    step outward in the first direction nothing else occupies. Run this AFTER
    the deletions, so coordinates the old wiring freed count as clear.
    """
    if not pl.get("shares"):
        return []
    occupied = exj("""
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const out = [];
    for (const id of ids) {
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c) continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      for (const p of (ps||[])) out.push([Math.round(p.x), Math.round(p.y)]);
    }
    return JSON.stringify(out);
    """, timeout=300)
    if len(occupied) < 20:
        raise SystemExit("only %d pins read while placing share ports -- "
                         "that is a read failure, refusing to guess"
                         % len(occupied))
    taken = {tuple(p) for p in occupied}
    jobs = []
    for s in pl["shares"]:
        x, y = s["at"]
        for dx, dy, prot in ((STUB, 0, 0), (-STUB, 0, 180),
                             (0, STUB, 90), (0, -STUB, 270)):
            if (x + dx, y + dy) not in taken:
                taken.add((x + dx, y + dy))
                jobs.append({"a": [x, y], "b": [x + dx, y + dy],
                             "net": s["net"], "rot": prot,
                             "num": "share:%s.%s" % (s["des"], s["pin"])})
                break
        else:
            raise SystemExit(
                "no clear direction to re-label %s.%s at (%d, %d) -- it would "
                "be left floating. Fix by hand." % (s["des"], s["pin"], x, y))
    return jobs


def apply_pcb(pl):
    """Swap the footprint. Pad nets are NOT written -- they come from the
    schematic via Design -> Update PCB from Schematic."""
    ensure_doc(PCB, DOC_PCB, "PCB")
    cur = exj("""
    const want = %s;
    const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
    for (const id of ids) {
      const c = await eda.pcb_PrimitiveComponent.get(id);
      if (!c || c.designator !== want) continue;
      const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      return JSON.stringify({id:id, x:c.x, y:c.y, rot:c.rotation, layer:c.layer,
        uid:c.uniqueId||'', lcsc:c.supplierId||'', fp:(c.footprint||{}).name||'',
        mfr:c.manufacturer||'', mfrId:c.manufacturerId||'',
        pads:(ps||[]).map(p=>[String(p.padNumber), p.net||'',
                              Math.round(p.x*1000)/1000,
                              Math.round(p.y*1000)/1000])});
    }
    return JSON.stringify(null);
    """ % js(pl["des"]), timeout=150)
    if not cur:
        raise SystemExit("no PCB component %s" % pl["des"])
    print("\nPCB: %s at (%s, %s) rot %s  %s"
          % (pl["des"], cur["x"], cur["y"], cur["rot"], cur["fp"]))

    r = exj("""
    const old = %s;
    try { await eda.pcb_PrimitiveComponent.delete(old.id); }
    catch (e) { return JSON.stringify({err:'delete: '+e.message}); }
    const d = await eda.lib_Device.getByLcscIds([%s]);
    const dev = d[0];
    const c = await eda.pcb_PrimitiveComponent.create(
        {libraryUuid:dev.libraryUuid, uuid:dev.uuid},
        old.layer, old.x, old.y, old.rot, false);
    if (!c) return JSON.stringify({err:'create returned nothing'});
    await eda.pcb_PrimitiveComponent.modify(c.primitiveId, {
        designator: old.des, uniqueId: old.uid,
        supplier: 'LCSC', supplierId: old.lcsc,
        manufacturer: old.mfr || undefined,
        manufacturerId: old.mfrId || undefined});
    const g = await eda.pcb_PrimitiveComponent.get(c.primitiveId);
    const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
    return JSON.stringify({id:c.primitiveId, des:g.designator,
        uid:g.uniqueId||'EMPTY', lcsc:g.supplierId||'',
        fp:(g.footprint||{}).name||'', x:g.x, y:g.y, rot:g.rotation,
        pads:(pads||[]).length,
        padlist:(pads||[]).map(p=>[String(p.padNumber), p.net||'',
            Math.round(p.x*1000)/1000, Math.round(p.y*1000)/1000])});
    """ % (js(dict(cur, des=pl["des"])), js(pl["code"])), timeout=250)
    if r.get("err"):
        raise SystemExit("PCB SWAP FAILED: %s" % r["err"])
    print("new footprint %s  designator=%s uniqueId=%s  %d pads at (%s,%s) rot %s"
          % (r["fp"], r["des"], r["uid"], r["pads"], r["x"], r["y"], r["rot"]))

    # Reusing the old x/y/rotation only works while the vendor shares the old
    # footprint's origin and axis convention. M1's did not -- every pad landed
    # 24-33 mil out and 90 degrees round -- so always re-seat onto the pads
    # that were there before, and say by how much.
    d, nx, ny, worst, res = padland.solve(
        {"x": r["x"], "y": r["y"], "pads": r["padlist"]}, cur["pads"])
    if d or abs(nx - r["x"]) > 0.01 or abs(ny - r["y"]) > 0.01:
        print("  re-seating: rotate %+d deg -> origin (%.2f, %.2f)"
              % (d, nx, ny))
        chk = exj("""
        const g = await eda.pcb_PrimitiveComponent.modify(%s,
            {x:%r, y:%r, rotation:%d});
        if (!g) return JSON.stringify({err:'modify returned nothing'});
        const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(%s);
        return JSON.stringify((ps||[]).map(p=>[String(p.padNumber),
            Math.round(p.x*1000)/1000, Math.round(p.y*1000)/1000]));
        """ % (js(r["id"]), nx, ny, (r["rot"] + d) % 360, js(r["id"])),
                  timeout=250)
        if isinstance(chk, dict) and chk.get("err"):
            raise SystemExit("re-seat failed: %s" % chk["err"])
        targets = [(p[2], p[3]) for p in cur["pads"]]
        off = max(min(math.hypot(x - qx, y - qy) for qx, qy in targets)
                  for _, x, y in chk)
        print("  MEASURED after re-seat: worst pad %.3f mil from where the "
              "old one sat" % off)
        if off > 2.0:
            raise SystemExit("pads are still more than 2 mil out -- do NOT "
                             "trust this placement")
    else:
        print("  pads already land on the old positions (worst %.3f mil)"
              % worst)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "plan"
    des = sys.argv[2] if len(sys.argv) > 2 else "U1"
    ensure_doc(SCH, DOC_SCH, "schematic")
    pl = build_plan(des)
    pl = reseat(pl, *fit_origin(pl))
    print_plan(pl)
    (STATE / ("plan_std_%s.json" % des)).write_text(
        json.dumps(pl, indent=1, ensure_ascii=False), encoding="utf-8")
    print("\nplan saved -> %s" % (STATE / ("plan_std_%s.json" % des)))

    problems = check_plan(pl)
    if cmd == "plan":
        print("\nDRY RUN -- nothing written. Re-run with `apply` to execute.")
        return
    if problems and "--force" not in sys.argv:
        raise SystemExit("\nrefusing to apply; fix the plan or pass --force")

    print("\n--- applying ---")
    ok = apply_plan(pl)
    apply_pcb(pl)
    print("\nNothing is saved. Next: Design -> Update PCB from Schematic, "
          "then run the verify.")
    if not ok:
        raise SystemExit("some ports failed -- see above")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
