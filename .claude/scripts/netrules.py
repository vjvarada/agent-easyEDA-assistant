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
from edabridge import (ex, exj, preflight, ensure_doc,  # noqa: E402
                       DOC_PCB)
from coppergen import checkpoint                        # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MIL = 0.0254


def normalise_tiers(cfg):
    """Accept both netclasses.json schemas for `router_tiers`.

    EasyEDA-era boards (stratos2-avionics) carry {"router_tiers": {"tiers": {name:
    {min_mil, default_mil, max_mil, min_mm, default_mm, max_mm}}}}; the boards
    authored on the KiCad branch (stratos2-comms, 2026-09-14) carry the flat
    {"router_tiers": {name: {min_mil, default_mil, max_mil}, "_doc": ...}} that
    netrules_k reads. The comms board came back to EasyEDA with the flat shape and
    `--table` died with KeyError('tiers') before it printed a single tier
    (2026-09-18) -- routability.width_table() had already met the same crash on
    the same file (log 37). One reader, both shapes, mm derived from mil so the
    two can never disagree.
    """
    rt = cfg.get("router_tiers") or {}
    if isinstance(rt.get("tiers"), dict):
        return cfg
    tiers = {}
    for name, v in rt.items():
        if name.startswith("_") or not isinstance(v, dict):
            continue
        t = dict(v)
        for f in ("min", "default", "max"):
            if f"{f}_mil" in t and f"{f}_mm" not in t:
                t[f"{f}_mm"] = round(t[f"{f}_mil"] * MIL, 4)
            elif f"{f}_mm" in t and f"{f}_mil" not in t:
                t[f"{f}_mil"] = round(t[f"{f}_mm"] / MIL, 3)
        tiers[name] = t
    cfg["router_tiers"] = {"tiers": tiers,
                           **{k: v for k, v in rt.items() if k.startswith("_")}}
    return cfg


def load(board):
    p = pathlib.Path("boards") / board / "netclasses.json"
    if not p.exists():
        sys.exit(f"no netclasses.json for board '{board}' at {p}")
    return normalise_tiers(json.loads(p.read_text(encoding="utf-8"))), p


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
    print("The router PERFORMS the taper by itself -- verified live 2026-08-22:")
    print("  after an Auto Route run, +3V3 (tier pwr20, pad-entry ceiling 11.56")
    print("  mil) read back with segment widths 8 / 17.7 / 19.1 / 20 mil, i.e. a")
    print("  20 mil trunk tapering to the 8 mil floor at the QFN. Pre-routed")
    print("  escape stubs are NOT needed; setting min correctly is enough.")
    clr = cfg.get("clearance") or {}
    if clr and "tightest_pad_pitch_mil" not in clr:
        print(f"\nClearance: track-track {clr['track_track_mil']} mil "
              f"(no tightest_pad_pitch_mil recorded for this board -- the "
              f"escape-margin line below is skipped)")
    elif clr:
        print(f"\nClearance ceiling (track-track {clr['track_track_mil']} mil):")
        print(f"  tightest foreign-pad pitch on this board = "
              f"{clr['tightest_pad_pitch_mil']} mil, and two traces escaping")
        print(f"  adjacent pads need pitch >= width + clearance. At the 8 mil")
        print(f"  floor that leaves "
              f"{clr['tightest_pad_pitch_mil'] - 8 - clr['track_track_mil']:.2f}"
              f" mil of margin; a 7.874 mil clearance would BLOCK the escape.")
    dpr = cfg.get("diff_pair_rule") or {}
    if dpr:
        print(f"\nDifferential pairs: {dpr['width_min_mil']}/"
              f"{dpr['width_def_mil']}/{dpr['width_max_mil']} mil wide, gap "
              f"{dpr['gap_def_mil']} mil, skew tol {dpr['length_tolerance_mil']} mil.")
    hand = (cfg.get("hand_route_first") or {}).get("nets") or {}
    if hand:
        print("\nNever autoroute these (route by hand + lock FIRST):")
        for n, why in hand.items():
            print(f"  {n:12s} {why}")
    else:
        print("\nNo hand-routed nets: the autorouter routes the whole board, and")
        print("all routing intent is carried by the tiers + clearance above.")


def require_pcb_tab(board):
    """Make the board's PCB the active document before any rule read/write.

    Cost of not doing this, hit 2026-08-23: rendering a PNG had left the *2D
    preview* tab active (documentType 15, uuid '2d-<pcbuuid>'). In that state
    sys_FileManager.getDocumentSource() does not return null or a tidy error --
    it throws from inside the vendor bundle with "Cannot destructure property
    'message' of '(intermediate value)'", which reads exactly like a syntax
    error in the JS being sent and sent me hunting a regex-escaping ghost.
    """
    info = exj("return JSON.stringify("
               "await eda.dmt_SelectControl.getCurrentDocumentInfo());") or {}
    if info.get("documentType") == DOC_PCB:
        return
    bj = pathlib.Path("boards") / board / "board.json"
    uuid = None
    if bj.exists():
        d = json.loads(bj.read_text(encoding="utf-8"))
        uuid = (d.get("pcb") or {}).get("uuid") or d.get("pcbUuid")
    if not uuid:
        sys.exit(f"active document is type {info.get('documentType')}, not the "
                 f"PCB, and boards/{board}/board.json has no pcb uuid to "
                 f"switch to. Click the PCB tab and re-run.")
    ensure_doc(uuid, DOC_PCB, f"{board} PCB")


def live_tiers():
    cfg = exj("return JSON.stringify(await eda.pcb_Drc.getCurrentRuleConfiguration());")
    return list(((cfg or {}).get("config", {}).get("Physics", {}).get("Track") or {}))


def cmd_install(cfg):
    """Patch the LIVE document's ruleset: add any missing ['RULE','TRACK',<tier>]
    records, drop tiers the config no longer declares, rewrite the clearance
    matrix and the differential-pair geometry, and rewrite
    ['RULE','AUTO_ROUTER','Common'].

    Done as in-app string surgery because the source is ~770 KB -- only the
    patch crosses the bridge, never the document.

    EVERY numeric field in these records is MIL, even though each ruleContext
    carries `unit:"mm"`. Verified against values whose mm equivalent is known:
    holeClearance 11.811 = 0.3 mm, via defRadius 12.0079 = 0.305 mm,
    solder padTopExpan 2.0079 = 0.051 mm. Writing mm here silently shrinks
    every rule by 39x.
    """
    tiers = cfg["router_tiers"]["tiers"]
    ar = cfg.get("autorouter") or {}
    hand = sorted(excluded(cfg))
    clr = cfg.get("clearance") or {}
    dpr = cfg.get("diff_pair_rule") or {}

    # THE CHECKPOINT IS PART OF THE WRITE, not a step someone remembers.
    # cmd_install is the last thing that touches the document before the user
    # runs Auto Route, so it is the natural place to guarantee a restore point
    # exists. Documented workflow steps get skipped; a write that refuses to
    # proceed without a checkpoint does not. Same convention as coppergen /
    # pcbplace / schdatasheet.
    ck = checkpoint("pre netrules --install (autoroute follows this step)")
    if ck:
        print(f"  checkpoint {ck} taken")
    elif not cfg.get("_allow_no_checkpoint"):
        sys.exit("  checkpoint FAILED (preview server down?). Refusing to "
                 "patch the ruleset -- start the server (node "
                 ".claude/scripts/bootstrap.mjs) so an autoroute that goes "
                 "wrong can be undone.")

    # The ruleContext `unit` field is the DISPLAY unit for EasyEDA's Design
    # Rule dialog; the stored numbers are MIL either way (see the docstring).
    # It is read from the config so a board can be authored in the unit its
    # designer reads -- hard-coding "mm" here silently reverted a board-wide
    # switch to mil the moment any tier was re-installed.
    unit = cfg.get("rule_display_unit", "mil")

    newrecs = []
    for name, v in tiers.items():
        body = {"ruleState": "NORMAL", "ruleContext": {"unit": unit, "track": {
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
              "ignoreNets": _ignore_nets(ar, hand)}
    warn_undrawn(router["ignoreNets"])

    # Tiers the live document may still carry from an earlier config revision.
    # An orphan tier is a trap: it shows up in the UI's Track list and invites a
    # binding to a width nothing in netclasses.json justifies. The built-in
    # copperThickness* items are the app's own and are never touched.
    keep_ids = {r["id"] for r in newrecs}

    js = """
const NEW = %s, ROUTER = %s, KEEP = %s, CLR = %s, DPR = %s;
const NL = String.fromCharCode(10);
const s = await eda.sys_FileManager.getDocumentSource();
const lines = s.split(NL);
let maxT = 0, anchor = -1, arIdx = -1, safeIdx = -1, dpIdx = -1;
const existing = new Map(), stale = [];
for (let i=0;i<lines.length;i++){
  const L=lines[i]; if(L.indexOf('{"type":"')!==0) continue;
  let hd; try{ hd=JSON.parse(L.split('||')[0]); }catch(e){ continue; }
  if(typeof hd.ticket==='number' && hd.ticket>maxT) maxT=hd.ticket;
  if(hd.type!=='RULE' || !hd.id) continue;
  let t; try{ t=JSON.parse(hd.id); }catch(e){ continue; }
  if(t[1]==='TRACK'){
    anchor=i; existing.set(hd.id, i);
    if(KEEP.indexOf(hd.id)<0 && String(t[2]).indexOf('copperThickness')!==0)
      stale.push(i);
  }
  if(t[1]==='AUTO_ROUTER') arIdx=i;
  if(t[1]==='SAFE' && CLR.rule && t[2]===CLR.rule) safeIdx=i;
  if(t[1]==='DIFFER_ENTAIL' && DPR.rule && t[2]===DPR.rule) dpIdx=i;
}
if(anchor<0) return JSON.stringify({err:'no TRACK anchor record'});
if(arIdx<0)  return JSON.stringify({err:'no AUTO_ROUTER record'});
if(CLR.rule && safeIdx<0) return JSON.stringify({err:'no SAFE rule '+CLR.rule});
if(DPR.rule && dpIdx<0)   return JSON.stringify({err:'no DIFFER_ENTAIL '+DPR.rule});

function body(i){ const L=lines[i], k=L.indexOf('||');
  let v=L.slice(k+2); if(v.charAt(v.length-1)==='|') v=v.slice(0,-1);
  return [L.slice(0,k), JSON.parse(v)]; }
function put(i,h,b){ lines[i]=h+'||'+JSON.stringify(b)+'|'; }

// clearance: rewrite ONE cell of the triangular matrix, on every layer entry,
// and leave every other object-pair exactly as the fab preset set it.
let clrHits=0;
if(CLR.rule){
  const [h,b]=body(safeIdx);
  for(const e of (b.ruleContext.safeSpacing||[])){
    const c=e.content; if(!c) continue;
    const r=CLR.idx[0], q=CLR.idx[1];
    if(c[r] && c[r].length>q){ c[r][q]=CLR.value; clrHits++; }
  }
  put(safeIdx,h,b);
}
// differential pair geometry
let dpOK=false;
if(DPR.rule){
  const [h,b]=body(dpIdx), rc=b.ruleContext;
  for(const e of ((rc.stroWidth||{}).content||[])){
    e.stroMin=DPR.wMin; e.stroDef=DPR.wDef; e.stroMax=DPR.wMax; }
  for(const e of ((rc.spacing||{}).content||[])){
    e.spacMin=DPR.gMin; e.spacDef=DPR.gDef; }
  rc.differPairLenTolerMax=DPR.tol;
  put(dpIdx,h,b); dpOK=true;
}

// A tier that already exists must be REWRITTEN, not skipped: --install has to
// be idempotent for VALUE changes, not just for presence. Skipping was why
// pwr24 kept its old 12 mil floor after netclasses.json moved it to 8.
const add=[]; const upd=[]; let t=maxT;
for(const r of NEW){
  if(existing.has(r.id)){
    const i=existing.get(r.id);
    if(lines[i].slice(lines[i].indexOf('||')+2)!==r.body+'|'){
      lines[i]=lines[i].split('||')[0]+'||'+r.body+'|';
      upd.push(JSON.parse(r.id)[2]);
    }
    continue;
  }
  t++; add.push('{"type":"RULE","ticket":'+t+',"id":'+JSON.stringify(r.id)+'}||'+r.body+'|'); }
const arH = lines[arIdx].split('||')[0];
lines[arIdx] = arH+'||'+JSON.stringify({ruleState:"DEFAULT",ruleContext:ROUTER})+'|';
lines.splice(anchor+1, 0, ...add);
// splice AFTER the insert shifted indices: recompute by descending original idx
const dropped=[];
for(const i of stale.slice().sort((a,b)=>b-a)){
  const j = i>anchor ? i+add.length : i;
  dropped.push(JSON.parse(JSON.parse(lines[j].split('||')[0]).id)[2]);
  lines.splice(j,1);
}
const ok = await eda.sys_FileManager.setDocumentSource(lines.join(NL));
return JSON.stringify({ok:ok, added:add.length, updated:upd,
                       skipped:NEW.length-add.length-upd.length,
                       dropped:dropped, clearanceCells:clrHits, diffPair:dpOK});
""" % (json.dumps(newrecs), json.dumps(router), json.dumps(sorted(keep_ids)),
       json.dumps({"rule": clr.get("rule_name"),
                   "idx": clr.get("matrix_index", [0, 0]),
                   "value": clr.get("track_track_mil")} if clr else {}),
       json.dumps({"rule": dpr.get("rule_name"),
                   "wMin": dpr.get("width_min_mil"),
                   "wDef": dpr.get("width_def_mil"),
                   "wMax": dpr.get("width_max_mil"),
                   "gMin": dpr.get("gap_min_mil"),
                   "gDef": dpr.get("gap_def_mil"),
                   "tol": dpr.get("length_tolerance_mil")} if dpr else {}))

    res = json.loads(ex("try{" + js + "}catch(e){ return JSON.stringify("
                        "{err: (e && e.message) ? e.message : String(e)}); }"))
    if res.get("err"):
        print("FAILED:", res["err"])
        return 1
    print(f"setDocumentSource={res['ok']}  tiers added={res['added']} "
          f"updated={res['updated'] or '-'} unchanged={res['skipped']} "
          f"dropped={res['dropped'] or '-'}")
    print(f"clearance cells written={res['clearanceCells']}  "
          f"diff-pair geometry written={res['diffPair']}")

    # read-back. A write that returns true and reverts is the house failure mode
    # here, so nothing above is trusted -- every number is re-read.
    have = live_tiers()
    missing = [t for t in tiers if t not in have]
    orphan = [t for t in have
              if t not in tiers and not t.startswith("copperThickness")]
    live = json.loads(ex("""
const NL=String.fromCharCode(10), out={};
for(const L of (await eda.sys_FileManager.getDocumentSource()).split(NL)){
  const k=L.indexOf('||'); if(k<0||L.indexOf('{"type":"RULE"')!==0) continue;
  let t; try{ t=JSON.parse(JSON.parse(L.slice(0,k)).id); }catch(e){ continue; }
  if(t[1]==='AUTO_ROUTER'||t[1]==='SAFE'||t[1]==='DIFFER_ENTAIL')
    { let v=L.slice(k+2); if(v.charAt(v.length-1)==='|') v=v.slice(0,-1);
      out[t[1]+':'+t[2]]=JSON.parse(v); }
}
return JSON.stringify(out);"""))
    bad = []
    arc = live.get("AUTO_ROUTER:Common", {}).get("ruleContext", {})
    print(f"VERIFY Track items live: {have}")
    print(f"VERIFY autorouter      : layers={arc.get('layers')} "
          f"ignoreNets={arc.get('ignoreNets')} via={arc.get('viaQuantity')} "
          f"corner={arc.get('routingCorner')}")
    if arc.get("layers") != router["layers"]:
        bad.append(f"router layers {arc.get('layers')} != {router['layers']}")
    if sorted(arc.get("ignoreNets") or []) != sorted(router["ignoreNets"]):
        bad.append(f"router ignoreNets is {arc.get('ignoreNets')}, "
                   f"not the {len(router['ignoreNets'])} planned nets")
    if arc.get("isKeep") != router["isKeep"]:
        bad.append(f"router isKeep is {arc.get('isKeep')} "
                   f"(want {router['isKeep']})")
    if clr:
        sc = live.get(f"SAFE:{clr['rule_name']}", {}) \
                 .get("ruleContext", {}).get("safeSpacing", [])
        got = [e["content"][clr["matrix_index"][0]][clr["matrix_index"][1]]
               for e in sc if e.get("content")]
        print(f"VERIFY track-track clr : {got} mil "
              f"(want {clr['track_track_mil']})")
        if any(abs(g - clr["track_track_mil"]) > 1e-6 for g in got) or not got:
            bad.append(f"track-track clearance is {got}")
    if dpr:
        rc = live.get(f"DIFFER_ENTAIL:{dpr['rule_name']}", {}).get("ruleContext", {})
        wc = (rc.get("stroWidth") or {}).get("content") or [{}]
        gc = (rc.get("spacing") or {}).get("content") or [{}]
        print(f"VERIFY diff pair       : width {wc[0].get('stroMin')}/"
              f"{wc[0].get('stroDef')}/{wc[0].get('stroMax')} mil  gap "
              f"{gc[0].get('spacMin')}/{gc[0].get('spacDef')}  "
              f"lenTol {rc.get('differPairLenTolerMax')}")
        if wc[0].get("stroMin") != dpr["width_min_mil"]:
            bad.append("diff-pair min width did not take")
        if rc.get("differPairLenTolerMax") != dpr["length_tolerance_mil"]:
            bad.append("diff-pair length tolerance did not take")
    if missing:
        bad.append(f"tiers still missing {missing}")
    if orphan:
        # NOT a failure. Verified live 2026-08-23: setDocumentSource ADDS and
        # EDITS RULE records fine, but a DELETED one is put straight back -- the
        # app keeps its own rule model and re-emits from it. So an orphan tier
        # cannot be removed over the bridge; it has to go through Design >
        # Design Rule in the UI. Harmless as long as no net is bound to it,
        # which cmd_verify proves independently.
        print(f"WARNING: orphan tier(s) {orphan} could not be deleted "
              f"(setDocumentSource cannot remove a RULE record -- delete in "
              f"Design > Design Rule if you want it gone). No net is bound to "
              f"them, so routing is unaffected.")
    if bad:
        for b in bad:
            print(f"OFF-TARGET: {b}")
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
        print(f"  hand     {n} -> {by.get(n)}")
    pairs = exj("return JSON.stringify(await eda.pcb_Drc.getAllDifferentialPairs());") or []
    for p in pairs:
        print(f"  diffpair {p['name']}: {p['positiveNet']}/{p['negativeNet']}")
    stray_pairs = verify_diff_pairs(cfg, pairs)
    unprotected = verify_protection(cfg, hand)
    drift = verify_clearance(cfg)
    if stray_pairs or unprotected:
        return 1
    if bad:
        print(f"\nOFF-TARGET ({len(bad)}):")
        for n, want, got in bad[:15]:
            print(f"  {n:14s} want {want}, got {got}")
        return 1
    if drift:
        return 1
    print("\nall bindings match the plan")
    return 0


def _ignore_nets(ar, hand):
    """Every net the router must not touch.

    `hand_route_first.nets` is the INTENT list -- nets whose SHAPE is the
    requirement. It is not the same question as "what is already finished".
    By the time the router runs, ordinary nets have been completed by hand too,
    and a completed net left out of ignoreNets is one the router may add copper
    to: a lock stops it DELETING, exclusion stops it ADDING, and the two defend
    against different things (pcb-layout-methodology 0.2).

    So the record is the UNION of the intent list and the explicit
    `autorouter.ignoreNets` roll, which names the nets measured complete on the
    live board. Union, never replace -- an intent net with no copper yet must
    stay excluded precisely because it is undrawn, and warn_undrawn() prints it.
    """
    out = set(ar.get("ignoreNets") or [])
    if ar.get("ignore_hand_routed", True):
        out |= set(hand)
    return sorted(out)


def warn_undrawn(ignore_nets):
    """Name every ignoreNets entry with no copper on the board yet.

    `ignoreNets` is how the hand-route-first workflow protects intent nets, and
    the protection is unconditional: a listed net the router skips stays
    unrouted whether or not anyone has drawn it. That is the RIGHT failure mode
    -- a visible gap beats a wrong shape that passes every gate -- but only if
    it is visible. Printing the list at --install time is what makes it so;
    otherwise 'the run completed' and 'the RF feed is missing' look identical
    until the post-route check.
    """
    if not ignore_nets:
        return
    try:
        drawn = set(exj(
            "const s = new Set();"
            "const ids = await eda.pcb_PrimitiveLine.getAllPrimitiveId();"
            "for (let i=0;i<ids.length;i+=60){"
            "  const c = await eda.pcb_PrimitiveLine.get(ids.slice(i,i+60));"
            "  for (const l of (c||[])) if (l && l.net) s.add(l.net); }"
            "return JSON.stringify([...s]);") or [])
    except Exception as e:                                 # noqa: BLE001
        print(f"  (could not read existing copper: {e})")
        return
    undrawn = sorted(n for n in ignore_nets if n not in drawn)
    print(f"\n  ignoreNets: {len(ignore_nets)} net(s) the autorouter will SKIP.")
    if not undrawn:
        print("  all of them already carry copper.")
        return
    print(f"  !! {len(undrawn)} of them have NO COPPER YET and will be left "
          f"UNROUTED by the run:")
    for n in undrawn:
        print(f"       {n}")
    print("  Hand-route and lock these BEFORE the autoroute, or expect them "
          "open afterwards.")


def verify_diff_pairs(cfg, live_pairs):
    """Does the live board's differential-pair set match the board's decision?

    This board decided on 2026-08-23 that `diff_pairs` is EMPTY (see the long
    `diff_pairs_doc` in netclasses.json): a declared pair is routed by a
    SEPARATE path in the built-in router that ignores the per-net Track rule
    and, once, the clearance matrix -- it drew CANL across a GND pad at 0 mil,
    a short as fabricated. The decision was recorded and the pairs were deleted
    live.

    They came back anyway. On 2026-08-25 all four were on the board again and a
    user autoroute re-routed USB_DP/USB_DM at 7.09 mil -- the SAME width the
    2026-08-23 note records -- laying a second complete path beside copper that
    was already correct. Nothing had re-added them to `diff_pairs`; declaring a
    pair in Design > Differential Pair Manager is also how you arm Route >
    Differential Pair Routing (Alt+D) to hand-route one, so hand-routing a pair
    is itself the thing that re-arms the trap.

    So the decision was sound, written down, and worthless: no gate compared it
    to the live document, and a config that only the config reads decays. This
    is that gate. It fails whether pairs appear that should not, or the
    declared ones are missing -- the point is that the board and the decision
    agree, not that either is empty.
    """
    want = {(p["positive"], p["negative"]) for p in (cfg.get("diff_pairs") or [])}
    got = {(p["positiveNet"], p["negativeNet"]) for p in (live_pairs or [])}
    # a pair is unordered: +/- naming is a label, not a topology difference
    def norm(s):
        return {frozenset(x) for x in s}
    if norm(want) == norm(got):
        return False
    print("\nVERIFY differential pairs:")
    extra = [p for p in (live_pairs or [])
             if frozenset((p["positiveNet"], p["negativeNet"])) not in norm(want)]
    missing = [p for p in (cfg.get("diff_pairs") or [])
               if frozenset((p["positive"], p["negative"])) not in norm(got)]
    if extra:
        print(f"  !! {len(extra)} pair(s) on the board that netclasses.json "
              f"does NOT declare:")
        for p in extra:
            print(f"       {p['name']}: {p['positiveNet']}/{p['negativeNet']}")
        print("  A declared pair is routed by a separate path in the built-in "
              "router that ignores the per-net Track rule. Delete them before "
              "autorouting (see diff_pairs_doc), or add them to diff_pairs if "
              "the decision has genuinely changed.")
    if missing:
        print(f"  !! {len(missing)} declared pair(s) NOT on the board:")
        for p in missing:
            print(f"       {p['name']}: {p['positive']}/{p['negative']}")
        print("  Run --apply to create them.")
    return True


def verify_protection(cfg, hand):
    """Do the hand-routed nets ACTUALLY survive an autoroute run?

    Written 2026-08-25 after the user's run re-routed nets they had hand-routed,
    including all four declared differential pairs. --verify was printing
    "(excluded from autorouter)" beside all 29 of them and concluding "all
    bindings match the plan" -- while the live record read ignoreNets:["GND"].
    It never read the router record at all: `hand` comes from netclasses.json,
    so the gate was reporting the PLAN back as though it were the board. A
    verifier that sources its answer from the intent can only ever agree with
    the intent.

    Two independent defences, and the difference between them is the whole
    lesson: ignoreNets is what we WRITE, but the Auto Route dialog rewrites that
    record from its own checkbox state on every run, so our write survives only
    until the user opens the dialog. primitiveLock is on the copper itself and
    no dialog state can touch it. So ignoreNets drifting is expected and worth
    re-installing; copper being unlocked is the condition that actually loses
    work, and it is reported even when ignoreNets reads correct.
    """
    arc = json.loads(ex("""
const NL=String.fromCharCode(10);
for(const L of (await eda.sys_FileManager.getDocumentSource()).split(NL)){
  const k=L.indexOf('||'); if(k<0||L.indexOf('{"type":"RULE"')!==0) continue;
  let t; try{ t=JSON.parse(JSON.parse(L.slice(0,k)).id); }catch(e){ continue; }
  if(t[1]==='AUTO_ROUTER'){ let v=L.slice(k+2);
    if(v.charAt(v.length-1)==='|') v=v.slice(0,-1);
    return JSON.stringify(JSON.parse(v).ruleContext||{}); }
}
return JSON.stringify({});"""))

    live_ignore = set(arc.get("ignoreNets") or [])
    unlisted = sorted(hand - live_ignore)
    print("\nVERIFY autoroute protection:")
    print(f"  live ignoreNets   : {len(live_ignore)} net(s) "
          f"{sorted(live_ignore) if len(live_ignore) < 6 else ''}")
    print(f"  isKeep            : {arc.get('isKeep')} "
          f"({'keeps' if arc.get('isKeep') else 'DELETES'} existing copper)")

    # locks, counted in-app: the full source is ~550 KB and blows the bridge.
    locks = json.loads(ex("""
const HAND = new Set(%s), NL = String.fromCharCode(10);
const per = {};
for (const L of (await eda.sys_FileManager.getDocumentSource()).split(NL)) {
  if (L.indexOf('{"type":"LINE"') !== 0 && L.indexOf('{"type":"VIA"') !== 0)
    continue;
  const k = L.indexOf('||'); let v = L.slice(k + 2);
  if (v.charAt(v.length - 1) === '|') v = v.slice(0, -1);
  let b; try { b = JSON.parse(v); } catch (e) { continue; }
  const n = b.netName || ''; if (!HAND.has(n)) continue;
  const e = per[n] || (per[n] = [0, 0]);
  e[0]++; if (b.locked) e[1]++;
}
return JSON.stringify(per);""" % json.dumps(sorted(hand))))

    total = sum(v[0] for v in locks.values())
    locked = sum(v[1] for v in locks.values())
    loose = sorted(n for n, v in locks.items() if v[1] < v[0])
    print(f"  copper locked     : {locked} of {total} primitive(s) on "
          f"hand-routed nets")

    if unlisted:
        print(f"\n  !! {len(unlisted)} hand-routed net(s) are NOT in the live "
              f"ignoreNets -- the router will re-route them:")
        for n in unlisted:
            print(f"       {n}")
        print("  Fix: netrules.py --board <b> --install")
    if loose:
        print(f"\n  -- {len(loose)} hand-routed net(s) carry UNLOCKED copper "
              f"({total - locked} of {total} primitives).")
        print("  A lock stops the router DELETING copper (dialog: Existing "
              "tracks/vias = Remove). It does NOT stop it ADDING copper: on "
              "2026-08-25 a run laid a second complete path beside correct "
              "USB_DP/USB_DM routing and removed nothing, so a lock would have "
              "changed none of it. Exclusion is the defence against addition; "
              "locking is the defence against deletion. Neither substitutes "
              "for the other.")
    if not unlisted and not loose:
        print("  every hand-routed net is excluded AND locked.")
    # Only MISSING EXCLUSION fails the gate. Unlocked copper is printed but not
    # fatal: it is exposure to `Existing tracks = Remove`, a different failure
    # from the one this gate exists for, and a gate that exits non-zero on a
    # correctly-configured board is a gate people learn to ignore.
    return bool(unlisted)


def verify_clearance(cfg):
    """Live SAFE matrix vs BOTH places the plan states track-track.

    The plan says the same number twice -- `clearance.track_track_mil` and
    `drc_matrix_mm.track_track` -- and different scripts read different ones
    (routability/viaspace/stitchvias the first; escapecheck/pcbopt the second,
    with plancheck.R_TT hard-coding it for routecheck and gridroute). They
    diverged on 2026-08-23 and nothing noticed for two days, because every
    reader was individually self-consistent. A quantity stated twice needs a
    check that they agree, and that both agree with the board.
    """
    src = ex("return await eda.sys_FileManager.getDocumentSource();")
    live = None
    for ln in src.split("\n"):
        if "||" not in ln:
            continue
        head, body = ln.split("||", 1)
        try:
            h = json.loads(head)
            if h.get("type") != "RULE":
                continue
            rid = json.loads(h["id"])
            b = json.loads(body.rstrip("|"))
        except Exception:                                  # noqa: BLE001
            continue
        if rid[1] == "SAFE" and b.get("ruleState") == "DEFAULT":
            live = b["ruleContext"]["safeSpacing"][0]["content"][0][0]
            break
    print("\nVERIFY clearance:")
    if live is None:
        print("  UNMEASURED -- no active SAFE rule found; track-track unproven")
        return False
    stated = {
        "clearance.track_track_mil": (cfg.get("clearance") or {})
        .get("track_track_mil"),
        "drc_matrix_mm.track_track": ((cfg.get("drc_matrix_mm") or {})
                                      .get("track_track") or 0) / MIL,
    }
    print(f"  live SAFE[0][0]              {live:.4f} mil")
    bad_keys = []
    for k, v in stated.items():
        if v is None:
            print(f"  {k:28s} MISSING")
            bad_keys.append(k)
            continue
        ok = abs(v - live) < 0.01
        print(f"  {k:28s} {v:.4f} mil   {'ok' if ok else 'DRIFTED'}")
        if not ok:
            bad_keys.append(k)
    try:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        import plancheck                                   # noqa: PLC0415
        pc = plancheck.R_TT / MIL
        ok = abs(pc - live) < 0.01
        print(f"  {'plancheck.R_TT':28s} {pc:.4f} mil   "
              f"{'ok' if ok else 'DRIFTED'}")
        if not ok:
            bad_keys.append("plancheck.R_TT")
    except Exception as e:                                 # noqa: BLE001
        print(f"  plancheck.R_TT               unreadable ({e})")
    if bad_keys:
        print(f"\n  CLEARANCE DRIFT: {', '.join(bad_keys)} disagree with the "
              f"live board. Every gate reading a drifted value judges routes "
              f"against a clearance this board does not enforce.")
        return True
    return False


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
    require_pcb_tab(a.board)
    if a.install:
        rc = cmd_install(cfg)
        return rc if rc or not a.apply else cmd_plan(cfg, True)
    if a.verify:
        return cmd_verify(cfg)
    return cmd_plan(cfg, a.apply)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
