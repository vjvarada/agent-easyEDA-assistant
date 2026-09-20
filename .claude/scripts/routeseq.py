#!/usr/bin/env python3
"""routeseq.py -- route the ladder ONE NET AT A TIME, in priority order.

USER DIRECTIVE 2026-09-20 (stratos2-comms): "we need to go more granular in
terms of the net-by-net routing so that all the nets are routed in sequence and
properly prioritized."

WHY A BATCH IS THE WRONG UNIT

`autoroute.py --tier N` hands the router a whole tier under `Selected Nets`.
Three things go wrong with that, and all three were measured on this board:

1. **"Completion first" is all-or-nothing.** Given 12 nets it built 27 segments,
   failed to complete the set, and rolled every one of them back -- reporting
   success, with the board byte-identical. One unroutable net poisons the batch.
   So `Speed first` is what this drives, not a flag.
2. **A batch cannot be attributed.** 27 nets routed and 1 refused arrives as a
   single +189-line delta; which net got what, and whether a net that was
   already whole quietly got a second parallel path, is not recoverable from it.
3. **Later nets rip up earlier ones.** Nothing protects a net finished in pass 1
   from being re-routed in pass 2, because the lock that would stop it is only
   applied at the end of the batch.

So: one net, verified, LOCKED, then the next. The lock is the ratchet -- it is
what makes the ORDER mean anything. Routing the most critical net first buys
nothing if the least critical one may rip it up an hour later.

BUT A BUS IS ONE UNIT, NOT N UNITS (--group)

The opposite mistake is just as expensive. Routed one at a time, each net of a
bus takes the best path through the corridor they all share and starves the
ones behind it. Measured 2026-09-20 on the SIM bus: net-by-net joined 5 of 7
and left SIM_DATA_M and SIM_RST_M walled out of U5's pin row, with U5.17 down
to 1.90 mm of outward escape behind a SIM_CLK_M trace the previous run had laid.
The same seven nets in ONE run joined 7 of 7. routing-order.json already says
which nets are like this -- its `method` field reads "router pass, one bus at a
time (clocked)" -- so read it rather than defaulting to one-at-a-time.

The unit is BLOCK -> BUS -> NET, in that order.

  python routeseq.py --board B --tiers 4,5            # dry run: the plan
  python routeseq.py --board B --tiers 4,5 --apply    # walk it
  python routeseq.py --board B --nets A,B --apply
  python routeseq.py --board B --tiers 4,5 --apply --start SIM_DET --limit 5

It journals to .tmp/routeseq-<board>.json after every net, so an interrupted
walk resumes where it stopped instead of re-running what already succeeded.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / ".claude" / "skills" / "easyeda-ui-dom" / "scripts"))

import autoroute as AR                                       # noqa: E402

PARTNETS_JS = """
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const cs  = await eda.pcb_PrimitiveComponent.get(ids);
const o = {};
for (let i = 0; i < ids.length; i++) {
  const c = cs[i]; if (!c) continue;
  const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(ids[i]);
  o[c.getState_Designator()] =
      (pins || []).filter(p => p.net).map(p => p.padNumber + ':' + p.net);
}
return o;
"""


POWER = {"GND", "+3V3", "+5V", "+1V1", "+4V0", "VBUS_USB", "VDD_EXT",
         "SIM_VDD", "BENCH_3V3", "GSM_VRTC"}


def blocks_of(board):
    """name -> {anchor, members} from pcbplan.json.

    A block's membership is the anchor PLUS its satellites: pcbplan lists only
    the satellites under `parts`, so taking that list alone loses the IC the
    block exists to serve, and every net of that IC then reads as foreign.
    """
    f = ROOT / "boards" / board / "pcbplan.json"
    out = {}
    for b in json.loads(f.read_text(encoding="utf-8"))["blocks"]:
        mem = {b["anchor"]} | {p["id"] for p in b.get("parts", [])}
        out[b["name"]] = {"anchor": b["anchor"], "members": mem}
    return out


def block_nets(board, partnets, blocks):
    """Per block: the nets wholly INSIDE it, and the nets that leave it.

    USER DIRECTIVE 2026-09-20: "route all nets within each block rather than
    routing the entire board at once ... connections between blocks can be made
    later." A net is INTERNAL only when every part carrying it is a member --
    a net with one foot outside is a cross-block net whose shape is decided by
    where the two blocks sit, not by anything inside either of them.

    Power and ground are excluded: they are DRAWN (inner regions plus a via
    drop per pin), not routed, so they are internal to every block and belong
    to none.
    """
    net2parts = {}
    for part, pins in partnets.items():
        for x in pins:
            net2parts.setdefault(x.split(":", 1)[1], set()).add(part)
    out = {}
    for name, b in blocks.items():
        mem = {m for m in b["members"] if m in partnets}
        nets = set()
        for m in mem:
            for x in partnets[m]:
                nets.add(x.split(":", 1)[1])
        nets -= POWER
        out[name] = {
            "anchor": b["anchor"], "members": sorted(mem),
            "intra": sorted(n for n in nets if net2parts[n] <= mem),
            "cross": sorted(n for n in nets if not net2parts[n] <= mem)}
    return out


def ignored(board):
    """Nets the router must not touch -- netclasses.json autorouter.ignoreNets.

    This is the ONLY durable way to keep a net hand-routed. Deleting the
    router's copper does not stop the next pass from drawing it again; on
    2026-09-20 the walk re-routed four LoRa nets minutes after they were
    cleared, because the exclusion lived in a chat message instead of the
    board's own rules file.
    """
    f = ROOT / "boards" / board / "netclasses.json"
    if not f.exists():
        return set()
    d = json.loads(f.read_text(encoding="utf-8"))
    return set((d.get("autorouter") or {}).get("ignoreNets") or [])


def ladder(board, tiers):
    f = ROOT / "boards" / board / "routing-order.json"
    rows = json.loads(f.read_text(encoding="utf-8"))["nets"]
    if isinstance(rows, dict):
        rows = [dict(net=k, **v) for k, v in rows.items()]
    want = {str(t) for t in tiers}
    # routing-order.json is ALREADY in ladder order within each tier; preserve
    # the file's own sequence rather than re-deriving it here. Re-deriving the
    # order in a second place is how two tools end up disagreeing about which
    # net is the most critical.
    return [r for r in rows if str(r.get("tier")) in want]


def one_piece(board, net):
    """Is this net joined, measured on the LIVE COPPER?

    netconnect is the authority -- it unions pads, vias, segments and every
    poured fill piece. The DRC ledger answers a different question (it names
    rat's-nest endpoints), and on this board it reported five nets open that
    were in fact whole.
    """
    p = subprocess.run([sys.executable, str(HERE / "netconnect.py"),
                        "--board", board, "--nets", net],
                       capture_output=True, text=True, timeout=600)
    for line in p.stdout.splitlines():
        if line.startswith(net + ":"):
            return ("one piece" in line), line.strip()
    return None, (p.stdout + p.stderr).strip()[-200:]


def settle(ex, exj, timeout):
    """Wait for the router to ACTUALLY finish.

    The progress element disappearing is not the end. After it went away this
    board kept moving for over three minutes (872 -> 813 -> 809 -> 807 lines)
    while the router ripped up and re-routed. Every measurement taken in that
    window described a board mid-flight, and one of them was used to conclude a
    net could not be routed at all. So the test is: no progress indicator AND
    the counts unchanged for QUIET consecutive polls.
    """
    QUIET = 4
    deadline = time.time() + timeout
    last, quiet, shown = None, 0, None
    while time.time() < deadline:
        time.sleep(5)
        busy = (ex("const p=document.querySelector('[class*=progress]');"
                   "return p?(p.textContent||'').trim().slice(0,40):'';")
                or {}).get("result")
        now = AR.counts(exj)
        if busy and busy != shown:
            print("      %s  lines %d vias %d" % (busy, now["lines"], now["vias"]),
                  flush=True)
            shown = busy
        if not busy and now == last:
            quiet += 1
            if quiet >= QUIET:
                return now, True
        else:
            quiet = 0
        last = now
    return AR.counts(exj), False


CENSUS_JS = """
const o = {};
for (const l of await eda.pcb_PrimitiveLine.getAll()) {
  const n = l.net || '-'; (o[n] = o[n] || [0,0])[0]++;
}
for (const v of await eda.pcb_PrimitiveVia.getAll()) {
  const n = v.net || '-'; (o[n] = o[n] || [0,0])[1]++;
}
return o;
"""


def census(exj):
    """Tracks and vias per net -- one bridge call."""
    return exj(CENSUS_JS, timeout=300) or {}


def collateral(before, after, routed):
    """Which OTHER nets lost copper while `routed` was being routed?

    The router deletes copper outside its own selection. Measured 2026-09-20:
    under `Selected Nets` with `Existing tracks = Keep` a run still reported
    vias 161 -> 160, and across the session 37 tracks and 5 vias went missing
    from nets nobody had selected. One of them was C19's +3V3 plane-drop stub,
    which stranded the main 3V3 rail's feed to U1.11 -- found only because a
    board-wide audit was run hours later for an unrelated reason.

    A batch run cannot notice this: its only number is a net delta, and copper
    gained on the selected nets hides copper lost elsewhere. One net at a time
    it is a subtraction, so it gets checked here, every time.
    """
    lost = []
    for net, (bl, bv) in before.items():
        if net == routed:
            continue
        al, av = after.get(net, (0, 0))
        if al < bl or av < bv:
            lost.append((net, bl - al, bv - av))
    return sorted(lost, key=lambda r: -(r[1] + r[2]))


def pin_access(board):
    """Did this run wall any pin in? -- runs pinaccess.py and returns its cut list.

    USER 2026-09-20: "make sure that you don't route long traces in a way in
    which they can cut off the pins. I moved traces away from the pins of the
    SIM card IC as well as the GSM IC so that I have access to the pins."

    Nothing else in the chain can see this. DRC is happy with a trace 0.25 mm
    off a foreign pad; escapecheck reads a placement snapshot and is blind to
    copper; and routequality would score the owner's own repair as a REGRESSION,
    because freeing those two pin rows cost 4.0 mm of extra copper. Length is
    the wrong objective on its own.
    """
    p = subprocess.run([sys.executable, str(HERE / "pinaccess.py"),
                        "--board", board],
                       capture_output=True, text=True, timeout=900)
    out, keep = [], False
    for line in p.stdout.splitlines():
        if line.startswith("CUT OFF BY COPPER"):
            keep = True
            continue
        if line.startswith("tight because"):
            keep = False
        if keep and line.strip():
            out.append(line.rstrip())
    return out


def lock_net(exj, net):
    """Lock this net's tracks so a later net's run cannot rip them up.

    Lines lock through modify() and it sticks (proved by read-back). VIAS DO
    NOT: the call returns truthy and changes nothing -- a via's lock is only
    settable as create()'s 9th argument. So the via count is REPORTED here,
    never claimed as locked.
    """
    js = ("const N=%s;" % json.dumps(net)) + """
const ids = await eda.pcb_PrimitiveLine.getAllPrimitiveId(N);
for (const id of ids) {
  try { await eda.pcb_PrimitiveLine.modify(id, {primitiveLock:true}); } catch(e){}
}
const ls = await eda.pcb_PrimitiveLine.get(await eda.pcb_PrimitiveLine.getAllPrimitiveId(N));
let lk = 0; for (const l of ls||[]) if (l.primitiveLock) lk++;
return {tracks:(ls||[]).length, locked:lk,
        vias:(await eda.pcb_PrimitiveVia.getAllPrimitiveId(N)).length};
"""
    return exj(js, timeout=300)


def route_one(ex, exj, net, layers, timeout):
    """Open, select, gate, Run, settle -- for one net, or one BUS."""
    nets = [net] if isinstance(net, str) else list(net)
    if (ex(AR.MODAL_COUNT_JS) or {}).get("result"):
        ex(AR.CANCEL_JS)
        time.sleep(0.6)
    if AR.open_dialog(ex) != "opened":
        return "dialog-refused", None
    try:
        sel = AR.select_nets(exj, nets)
        if not sel.get("ok") or not sel["picked"]:
            return "empty-selection", None
        raw = ex(AR.set_controls_js(layers, completion=False)) or {}
        if raw.get("result") is None:
            return "controls-failed:%s" % (raw.get("error") or "?"), None
        back = (ex(AR.PROBE_JS) or {}).get("result") or {}
        want = {AR.LAYER_ROW[x] for x in layers}
        for rr in back.get("rows", []):
            if rr["text"] != "All Layers" and rr["active"] != (rr["text"] in want):
                return "layers-wrong", None
        live = exj("return (await eda.pcb_SelectControl."
                   "getAllSelectedPrimitives_PrimitiveId()).length;", timeout=120)
        if not live:
            return "selection-lost", None
        if (ex(AR.RUN_JS) or {}).get("result") != "run":
            return "run-refused", None
        after, done = settle(ex, exj, timeout)
        return ("ok" if done else "timeout"), after
    finally:
        ex(AR.CANCEL_JS)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--tiers", default="4,5")
    ap.add_argument("--nets", help="explicit comma list instead of --tiers")
    ap.add_argument("--block", help="route only the nets wholly INSIDE this "
                                    "pcbplan block (cross-block nets later)")
    ap.add_argument("--list-blocks", action="store_true",
                    help="every block, its internal nets and their state")
    ap.add_argument("--layers", default="TOP,BOTTOM")
    ap.add_argument("--start", help="begin at this net in the ladder")
    ap.add_argument("--limit", type=int, help="stop after N nets")
    ap.add_argument("--group", action="store_true",
                    help="route the whole selection in ONE router run instead "
                         "of one net at a time. Use it for a BUS: routed "
                         "singly, each net takes the best path through the "
                         "shared corridor and starves the ones behind it -- on "
                         "stratos2-comms the SIM bus routed net-by-net left "
                         "SIM_DATA_M and SIM_RST_M walled out of U5's pin row. "
                         "routing-order.json says so per net in `method`.")
    ap.add_argument("--timeout", type=float, default=240.0, help="per net")
    ap.add_argument("--apply", action="store_true", help="actually route")
    a = ap.parse_args(argv)

    from eda_ui import ex                                     # noqa: PLC0415
    from edabridge import exj, preflight, DOC_PCB             # noqa: PLC0415
    preflight(DOC_PCB)

    layers = [x.strip().upper() for x in a.layers.split(",") if x.strip()]
    for x in layers:
        if x not in AR.LAYER_ROW:
            print("unknown layer %s" % x)
            return 2

    if a.block or a.list_blocks:
        partnets = exj(PARTNETS_JS, timeout=600)
        bn = block_nets(a.board, partnets, blocks_of(a.board))
        skip0 = ignored(a.board)
        if a.list_blocks:
            print("%-20s %-7s %5s %5s  %s"
                  % ("BLOCK", "ANCHOR", "intra", "cross", "internal nets"))
            for name in sorted(bn, key=lambda k: -len(bn[k]["intra"])):
                v = bn[name]
                tag = ["%s%s" % (n, "*" if n in skip0 else "")
                       for n in v["intra"]]
                print("%-20s %-7s %5d %5d  %s"
                      % (name, v["anchor"], len(v["intra"]),
                         len(v["cross"]), ", ".join(tag) or "-"))
            print("\n* = held for hand routing (autorouter.ignoreNets).")
            print("A block with 0 internal nets is an INTERFACE block: every "
                  "signal it owns leaves it, so there is nothing to route "
                  "inside it and its work is all cross-block.")
            return 0
        if a.block not in bn:
            print("no block %r. Known: %s" % (a.block, ", ".join(sorted(bn))))
            return 2
        v = bn[a.block]
        print("block %s (anchor %s): members %s"
              % (a.block, v["anchor"], ", ".join(v["members"])))
        print("  internal : %s" % (", ".join(v["intra"]) or "NONE"))
        print("  crossing : %s\n" % (", ".join(v["cross"]) or "none"))
        order = {r["net"]: i for i, r in enumerate(
            ladder(a.board, ["0", "1", "2", "3", "4", "5", "6"]))}
        rows = sorted(({"net": n, "tier": "-", "class": "-", "span_mm": "-"}
                       for n in v["intra"]),
                      key=lambda r: order.get(r["net"], 10**6))
    elif a.nets:
        rows = [{"net": n.strip(), "tier": "-", "class": "-", "span_mm": "-"}
                for n in a.nets.split(",") if n.strip()]
    else:
        rows = ladder(a.board, [t.strip() for t in a.tiers.split(",")])
    skip = ignored(a.board)
    held = [r["net"] for r in rows if r["net"] in skip]
    rows = [r for r in rows if r["net"] not in skip]
    if held:
        print("%d net(s) held for HAND ROUTING (netclasses.json "
              "autorouter.ignoreNets), not offered to the router:" % len(held))
        print("   " + ", ".join(held) + "\n")
    if a.start:
        names = [r["net"] for r in rows]
        if a.start not in names:
            print("--start %s is not in this ladder slice" % a.start)
            return 2
        rows = rows[names.index(a.start):]
    if a.limit:
        rows = rows[:a.limit]

    print("%d net(s), in ladder order, layers %s, strategy Speed first, "
          "one net per router run\n" % (len(rows), "+".join(layers)))
    if not a.apply:
        for i, r in enumerate(rows, 1):
            print("%3d. tier %-2s %-18s %-12s span %s mm"
                  % (i, r.get("tier"), r["net"], r.get("class", "-"),
                     r.get("span_mm", "-")))
        print("\nDRY RUN -- re-run with --apply to route.")
        return 0

    jf = ROOT / ".tmp" / ("routeseq-%s.json" % a.board)
    jf.parent.mkdir(parents=True, exist_ok=True)
    log = json.loads(jf.read_text(encoding="utf-8")) if jf.exists() else {}

    if a.group:
        nets = [r["net"] for r in rows]
        print("ONE router run for all %d net(s): %s\n"
              % (len(nets), ", ".join(nets)))
        before = AR.counts(exj)
        cbefore = census(exj)
        status, after = None, None
        for attempt in (1, 2, 3):
            status, after = route_one(ex, exj, nets, layers, a.timeout)
            if after is not None:
                break
            print("   %s -- retry %d" % (status, attempt), flush=True)
            time.sleep(3)
        if after is None:
            print("FAILED: %s" % status)
            return 2
        print("   %s  %+d lines %+d vias"
              % (status, after["lines"] - before["lines"],
                 after["vias"] - before["vias"]))
        done = 0
        for net in nets:
            joined, detail = one_piece(a.board, net)
            lk = lock_net(exj, net) if joined else {"tracks": 0, "locked": 0,
                                                    "vias": 0}
            done += bool(joined)
            print("   %-16s %s%s" % (net, "JOINED" if joined else "STILL OPEN",
                                     ("  locked %d/%d" % (lk["locked"],
                                                          lk["tracks"]))
                                     if joined else ""))
            log[net] = {"result": status, "joined": bool(joined),
                        "lock": lk, "detail": detail, "grouped_with": nets}
        lost = collateral(cbefore, census(exj), None)
        lost = [x for x in lost if x[0] not in nets]
        if lost:
            print("   !! COLLATERAL -- other nets lost copper:")
            for ln, dln, dvn in lost[:8]:
                print("        %-16s -%d track(s) -%d via(s)" % (ln, dln, dvn))
        jf.write_text(json.dumps(log, indent=1), encoding="utf-8")
        cut = pin_access(a.board)
        if cut:
            print("\n!! THIS RUN WALLED PINS IN:")
            for line in cut:
                print("  " + line)
        print("\n%d/%d joined.  journal: %s" % (done, len(nets), jf))
        return 0

    for i, r in enumerate(rows, 1):
        net = r["net"]
        head = "%3d/%d  %-18s tier %-2s" % (i, len(rows), net, r.get("tier"))
        joined, detail = one_piece(a.board, net)
        if joined:
            lk = lock_net(exj, net)
            print("%s  already joined -- locked %d/%d tracks, not routed"
                  % (head, lk["locked"], lk["tracks"]))
            log[net] = {"result": "already-joined", "joined": True, "lock": lk}
            jf.write_text(json.dumps(log, indent=1), encoding="utf-8")
            continue
        before = AR.counts(exj)
        cbefore = census(exj)
        print("%s  routing..." % head, flush=True)
        # The menu drive is flaky in a way that has nothing to do with the net:
        # the dialog intermittently refuses to open, and Run is occasionally
        # not in the DOM yet when it is looked for. Those must not cost the net
        # its place in the walk -- a transient is retried, a real refusal
        # (empty selection, wrong layers) is not, because repeating it would
        # just route onto the wrong layers twice.
        TRANSIENT = ("dialog-refused", "run-refused", "selection-lost")
        for attempt in (1, 2, 3):
            status, after = route_one(ex, exj, net, layers, a.timeout)
            if after is not None or not (
                    status in TRANSIENT or status.startswith("controls-failed")):
                break
            print("      %s -- retry %d" % (status, attempt), flush=True)
            time.sleep(3)
        if after is None:
            print("      FAILED: %s" % status)
            log[net] = {"result": status, "joined": False}
            jf.write_text(json.dumps(log, indent=1), encoding="utf-8")
            continue
        joined, detail = one_piece(a.board, net)
        lk = lock_net(exj, net) if joined else {"tracks": 0, "locked": 0, "vias": 0}
        dl = after["lines"] - before["lines"]
        dv = after["vias"] - before["vias"]
        print("      %s  %+d lines %+d vias  -> %s%s"
              % (status, dl, dv, "JOINED" if joined else "STILL OPEN",
                 (", locked %d/%d tracks (%d vias unlockable)"
                  % (lk["locked"], lk["tracks"], lk["vias"])) if joined else ""))
        if not joined:
            print("      %s" % detail)
        lost = collateral(cbefore, census(exj), net)
        if lost:
            print("      !! COLLATERAL -- other nets lost copper in this run:")
            for ln, dln, dvn in lost[:8]:
                print("           %-16s -%d track(s) -%d via(s)" % (ln, dln, dvn))
            print("           roll back to the pre-walk checkpoint if any of "
                  "those are hand-routed or power nets.")
        log[net] = {"result": status, "joined": bool(joined),
                    "d_lines": dl, "d_vias": dv, "lock": lk, "detail": detail,
                    "collateral": lost}
        jf.write_text(json.dumps(log, indent=1), encoding="utf-8")

    done = sum(1 for r in rows if log.get(r["net"], {}).get("joined"))
    cut = pin_access(a.board)
    if cut:
        print("\nPIN ACCESS after this walk:")
        for line in cut:
            print("  " + line)
    print("\n%d/%d joined.  journal: %s" % (done, len(rows), jf))
    return 0


if __name__ == "__main__":
    sys.exit(main())
