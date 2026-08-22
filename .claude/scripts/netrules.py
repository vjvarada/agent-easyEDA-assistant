#!/usr/bin/env python3
"""netrules.py -- push a board's rules-as-code (boards/<b>/netclasses.json) into
the live PCB's per-net rule bindings, so the BUILT-IN EasyEDA autorouter routes
each net at the right width.

WHAT IS SCRIPTABLE AND WHAT IS NOT (verified live on V3.2.149, 2026-08-22):

  pcb_Drc.overwriteCurrentRuleConfiguration()  SILENT NO-OP. Returns `undefined`
      and changes nothing -- both when adding a NEW named Track item and when
      editing an existing item's numbers. It is NOT, however, the write path:
  pcb_Drc.saveRuleConfiguration(cfg, name, true)  WORKS -- but ONLY if you pass
      the INNER config object. Passing the {name, config} wrapper that
      getCurrentRuleConfiguration() hands back returns false. This writes the
      STORED preset; the live board keeps its own document-local copy, which
      does NOT refresh from it.
  sys_FileManager.setDocumentSource()          the route to the LIVE ruleset.
      The board's rules are document records: ['RULE','TRACK',<name>] holds a
      tier (stroMin/stroDef/stroMax, in MIL), ['RULE','AUTO_ROUTER','Common']
      holds the router's own config, and one RULE_SELECTOR per net binds them.
      `--install` patches these in-app so only the patch crosses the bridge.
  pcb_Drc.overwriteNetRules()                  WORKS. Returns true, and lands in
      the RULE_SELECTOR records -- i.e. it persists with the DOCUMENT, it is not
      session-only.
  pcb_Drc.createDifferentialPair()             WORKS. Returns true, reads back.
  pcb_Drc.createNetClass()                     no-op -- which is why this tool
      binds per-NET instead of per-class. Same outcome, different level.

THE NECK-DOWN MECHANISM. A Track rule item is a min/default/max triple, not a
single number. The router lays the net at `default`; `min` is the narrowest the
DRC will accept. Setting min < default is what makes a fat trunk tapering into a
fine-pitch pin LEGAL. It does NOT by itself make the router perform the taper --
see `--table` output for the escape-stub workflow that makes it deterministic.

Usage:
  python netrules.py --board <b> --table     # what to create in the UI
  python netrules.py --board <b>             # dry run: show planned bindings
  python netrules.py --board <b> --apply     # bind nets + create diff pairs
  python netrules.py --board <b> --verify    # read back from the live board
Exit 0 ok / 1 problem.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from edabridge import ex, exj, preflight  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MIL = 0.0254


def load(board):
    p = pathlib.Path("boards") / board / "netclasses.json"
    if not p.exists():
        sys.exit(f"no netclasses.json for board '{board}' at {p}")
    return json.loads(p.read_text(encoding="utf-8")), p


def excluded(cfg):
    """Nets the autorouter must not touch: hand-routed intent nets plus any
    explicit extras (single-pad nets, etc.)."""
    hand = set((cfg.get("hand_route_first") or {}).get("nets") or {})
    hand |= set((cfg.get("autorouter") or {}).get("ignore_extra") or [])
    return hand


def net_to_tier(cfg):
    """{net: tier_name}, hand-routed nets excluded.

    Prefers the PER-NET map, which is computed from each net's own measured
    pad-entry ceiling. Falls back to the class-level router_tier only for nets
    the map does not cover -- a class width is wrong whenever ceilings differ
    inside the class (+5V and +3V3 are both pwr-main but measure 34.46 and
    11.56 mil, and a class tier drags the loose one down to the tight one).
    """
    hand = excluded(cfg)
    out = {n: t for n, t in (cfg.get("net_tier") or {}).items() if n not in hand}
    for c in cfg["classes"]:
        tier = c.get("router_tier")
        if not tier:
            continue
        for n in c["nets"]:
            if n not in hand and n not in out:
                out[n] = tier
    return out, hand


def cmd_table(cfg):
    t = cfg["router_tiers"]
    pe = cfg.get("pad_entry", {})
    print("Width tiers this board declares. `--install` writes them into the live\n"
          "document; they also appear in Design > Design Rule > Physics > Track.\n")
    print(f"  {'name':8s} {'min':>10s} {'default':>10s} {'max':>10s}   purpose")
    print("  " + "-" * 74)
    for name, v in t["tiers"].items():
        print(f"  {name:8s} {v['min_mm']:>8.4f}mm {v['default_mm']:>8.4f}mm "
              f"{v['max_mm']:>8.4f}mm   {v['default_mil']} mil nominal")
    print("\n  (EasyEDA's Track dialog takes mm. Same numbers in mil:)")
    for name, v in t["tiers"].items():
        print(f"  {name:8s} {v['min_mil']:>8} mil {v['default_mil']:>8} mil "
              f"{v['max_mil']:>8} mil")
    if pe:
        print(f"\nWhy 10 mil and not 12 for fine-pitch signals:")
        print(f"  pad-entry ceiling = {pe['ceiling_mil']} mil "
              f"(pitch {pe['qfn_pitch_mil']} / pad {pe['qfn_pad_width_mil']} / "
              f"track-pad {pe['track_pad_clearance_mil']})")
        print(f"  {pe['nets_under_12mil']} of 89 nets end on a pad under 12 mil; "
              f"{pe['nets_at_7p9mil']} on a 7.9 mil pad.")
    print("\nmin < default is the NECK: it makes a narrowed pad entry DRC-legal.")
    print("To make the taper actually happen (the router will not neck on its own):")
    print("  1. pre-route the fine-pitch escapes at the min width, then LOCK them")
    print("  2. autoroute -- the router starts from the escape end, in open field,")
    print("     and uses the fat default width there")
    hand = (cfg.get("hand_route_first") or {}).get("nets") or {}
    if hand:
        print("\nNever autoroute these (route by hand + lock FIRST):")
        for n, why in hand.items():
            print(f"  {n:12s} {why}")


def live_tiers():
    cfg = exj("return JSON.stringify(await eda.pcb_Drc.getCurrentRuleConfiguration());")
    return list(((cfg or {}).get("config", {}).get("Physics", {}).get("Track") or {}))


def cmd_install(cfg):
    """Patch the LIVE document's ruleset: add any missing ['RULE','TRACK',<tier>]
    records and rewrite ['RULE','AUTO_ROUTER','Common'].

    Done as in-app string surgery because the source is ~770 KB -- only the
    patch crosses the bridge, never the document. Track values in the document
    source are MIL (stroMin/stroDef/stroMax), not mm.
    """
    tiers = cfg["router_tiers"]["tiers"]
    ar = cfg.get("autorouter") or {}
    hand = sorted(excluded(cfg))

    newrecs = []
    for name, v in tiers.items():
        body = {"ruleState": "NORMAL", "ruleContext": {"unit": "mm", "track": {
            "isOpen": True, "content": [{"layerId": 1,
                                         "stroMin": v["min_mil"],
                                         "stroDef": v["default_mil"],
                                         "stroMax": v["max_mil"]}]}}}
        # compact separators are REQUIRED: the app stores ids unspaced, so a
        # default json.dumps (["RULE", "TRACK", ...]) never matches on re-run
        # and --install stops being idempotent.
        newrecs.append({"id": json.dumps(["RULE", "TRACK", name],
                                         separators=(",", ":")),
                        "body": json.dumps(body, separators=(",", ":"))})

    router = {"routingCorner": ar.get("routingCorner", "L45"),
              "isKeep": ar.get("isKeep", 0),
              "viaQuantity": ar.get("viaQuantity", "LESS"),
              "routingEffectPriority": ar.get("routingEffectPriority",
                                              "COMPLETION_FIRST"),
              "layers": ar.get("layers", [1, 2]),
              "ignoreNets": hand if ar.get("ignore_hand_routed", True) else []}

    js = """
const NEW = %s, ROUTER = %s;
const NL = String.fromCharCode(10);
const s = await eda.sys_FileManager.getDocumentSource();
const lines = s.split(NL);
let maxT = 0, anchor = -1, arIdx = -1;
const existing = new Set();
for (let i=0;i<lines.length;i++){
  const L=lines[i]; if(L.indexOf('{"type":"')!==0) continue;
  let hd; try{ hd=JSON.parse(L.split('||')[0]); }catch(e){ continue; }
  if(typeof hd.ticket==='number' && hd.ticket>maxT) maxT=hd.ticket;
  if(hd.type==='RULE' && hd.id){
    if(hd.id.indexOf('"TRACK"')>=0){ anchor=i; existing.add(hd.id); }
    if(hd.id.indexOf('AUTO_ROUTER')>=0) arIdx=i;
  }
}
if(anchor<0) return JSON.stringify({err:'no TRACK anchor record'});
if(arIdx<0)  return JSON.stringify({err:'no AUTO_ROUTER record'});
const add=[]; let t=maxT;
for(const r of NEW){ if(existing.has(r.id)) continue;
  t++; add.push('{"type":"RULE","ticket":'+t+',"id":'+JSON.stringify(r.id)+'}||'+r.body+'|'); }
const arH = lines[arIdx].split('||')[0];
lines[arIdx] = arH+'||'+JSON.stringify({ruleState:"DEFAULT",ruleContext:ROUTER})+'|';
lines.splice(anchor+1, 0, ...add);
const ok = await eda.sys_FileManager.setDocumentSource(lines.join(NL));
return JSON.stringify({ok:ok, added:add.length, skipped:NEW.length-add.length});
""" % (json.dumps(newrecs), json.dumps(router))

    res = json.loads(ex(js))
    if res.get("err"):
        print("FAILED:", res["err"])
        return 1
    print(f"setDocumentSource={res['ok']}  tiers added={res['added']} "
          f"already present={res['skipped']}")

    have = live_tiers()
    missing = [t for t in tiers if t not in have]
    livear = ex("const s=await eda.sys_FileManager.getDocumentSource();"
                "const L=s.split(String.fromCharCode(10))"
                ".find(x=>x.indexOf('AUTO_ROUTER')>=0);"
                "return L? L.split('||')[1] : '';")
    print(f"VERIFY Track items live: {have}")
    print(f"VERIFY autorouter      : {livear.rstrip('|')}")
    if missing:
        print(f"OFF-TARGET: tiers still missing {missing}")
        return 1
    if json.dumps(router["layers"], separators=(",", ":")) not in livear:
        print("OFF-TARGET: router layer list did not take")
        return 1
    print("install verified")
    return 0


def cmd_plan(cfg, apply_it):
    mapping, hand = net_to_tier(cfg)
    have = live_tiers()
    want = sorted({t for t in mapping.values()})
    missing = [t for t in want if t not in have]

    print(f"live Track rule items: {have}")
    print(f"tiers this plan needs: {want}")
    if missing:
        print(f"\nMISSING from the live rule config: {missing}")
        print("These cannot be created over the API (overwriteCurrentRuleConfiguration")
        print("is a silent no-op). Run `--table` and create them in the UI first.")
        return 1

    rules = exj("return JSON.stringify(await eda.pcb_Drc.getNetRules());")
    by = {r["name"]: r for r in rules}
    changes, unknown = [], []
    for net, tier in sorted(mapping.items()):
        r = by.get(net)
        if r is None:
            unknown.append(net)
            continue
        if r.get("Track") != tier:
            changes.append((net, r.get("Track"), tier))
    print(f"\n{len(mapping)} nets mapped, {len(changes)} need a change, "
          f"{len(hand)} hand-routed (left at 'default')")
    for net, old, new in changes[:12]:
        print(f"  {net:14s} {str(old):20s} -> {new}")
    if len(changes) > 12:
        print(f"  ... and {len(changes)-12} more")
    if unknown:
        print(f"  NOT ON BOARD (skipped): {unknown}")

    pairs = cfg.get("diff_pairs") or []
    livep = {p["name"] for p in
             (exj("return JSON.stringify(await eda.pcb_Drc.getAllDifferentialPairs());") or [])}
    todo = [p for p in pairs if p["name"] not in livep]
    print(f"\ndiff pairs: {len(pairs)} declared, {len(todo)} to create "
          f"({sorted(livep)} already live)")

    if not apply_it:
        print("\n(dry run -- pass --apply to write)")
        return 0

    for net, _old, new in changes:
        by[net]["Track"] = new
    ok = ex("const n=%s; return await eda.pcb_Drc.overwriteNetRules(n);"
            % json.dumps(list(by.values())))
    print(f"\noverwriteNetRules -> {ok}")
    for p in todo:
        r = ex("try{ return JSON.stringify(await eda.pcb_Drc.createDifferentialPair("
               "%s,%s,%s)); }catch(e){ return 'ERR='+e.message; }"
               % (json.dumps(p["name"]), json.dumps(p["positive"]),
                  json.dumps(p["negative"])))
        print(f"  diffpair {p['name']:6s} {p['positive']}/{p['negative']} -> {r}")
    return cmd_verify(cfg)


def cmd_verify(cfg):
    mapping, hand = net_to_tier(cfg)
    rules = exj("return JSON.stringify(await eda.pcb_Drc.getNetRules());")
    by = {r["name"]: r.get("Track") for r in rules}
    bad = [(n, t, by.get(n)) for n, t in mapping.items()
           if n in by and by.get(n) != t]
    tiers = {}
    for n, t in mapping.items():
        if by.get(n) == t:
            tiers[t] = tiers.get(t, 0) + 1
    print("VERIFY per-net Track bindings:")
    for t, c in sorted(tiers.items()):
        d = cfg["router_tiers"]["tiers"].get(t, {})
        print(f"  {t:8s} {c:3d} nets @ {d.get('default_mil','?')} mil "
              f"(min {d.get('min_mil','?')})")
    for n in sorted(hand):
        print(f"  hand     {n} -> {by.get(n)}  (excluded from autorouter)")
    pairs = exj("return JSON.stringify(await eda.pcb_Drc.getAllDifferentialPairs());") or []
    for p in pairs:
        print(f"  diffpair {p['name']}: {p['positiveNet']}/{p['negativeNet']}")
    if bad:
        print(f"\nOFF-TARGET ({len(bad)}):")
        for n, want, got in bad[:15]:
            print(f"  {n:14s} want {want}, got {got}")
        return 1
    print("\nall bindings match the plan")
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--table", action="store_true",
                    help="print the width tiers this board declares")
    ap.add_argument("--install", action="store_true",
                    help="patch the live doc: add Track tiers + router config")
    ap.add_argument("--apply", action="store_true",
                    help="bind nets to tiers + create diff pairs")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)

    cfg, _ = load(a.board)
    if a.table:
        cmd_table(cfg)
        return 0
    preflight()
    if a.install:
        rc = cmd_install(cfg)
        return rc if rc or not a.apply else cmd_plan(cfg, True)
    if a.verify:
        return cmd_verify(cfg)
    return cmd_plan(cfg, a.apply)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
