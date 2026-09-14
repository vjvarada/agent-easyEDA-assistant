#!/usr/bin/env python3
"""refplace_k.py -- learn a block's internal placement from a board a HUMAN laid out, and
stamp it onto a new board that uses the same part.

    python refplace_k.py learn --from stratos2-avionics-kicad --to stratos2-comms-kicad
    python refplace_k.py learn --from stratos2-avionics-kicad --to stratos2-comms-kicad --write
    python refplace_k.py show  --board stratos2-comms-kicad --anchor U1

WHY THIS EXISTS. The composer solves a block's insides from rules -- put each satellite at the
pin it serves, push overlaps apart, pull the rest back in. That reaches a legal arrangement and
it does not reach a GOOD one, because "good" for an IC's support components is a convention the
part's own designers published and its reference boards follow: which side the decoupling sits
on, how the crystal faces, how far the load caps stand off, where the flash goes.

The strongest available source of that convention for this project is not online. It is
`boards/stratos2-avionics-kicad`, which carries the placement of a board that was actually
FABRICATED, laid out by hand, and 102 of stratos2-comms's 131 parts are the same LCSC part as
one on it -- including the RP2350 (U1), its crystal (X1), its QSPI flash (U6), the CAN
transceiver, the stack header and the USB-C connector.

Measured there, the human's RP2350 convention is precise and completely unlike what a rule
solver produces:

    two COLUMNS of 0402 decoupling at dx = -6.16 / +5.85 mm, ~1.0 mm apart in y,
      rotated to face the package (180 on the left, 0 on the right)
    two ROWS at dy = -6.6 / +6.4 mm, rotated +-90
    every cap 2.26 to 3.20 mm from its nearest pad
    the crystal above the package at (-3.25, +6.54) rot 180, load caps flanking it
    the flash diagonally off the bottom-left corner at (-8.08, -7.94)
    the USB series pair below at dy = -10.78, on a shared axis

So: measure those slots once, store them as a template keyed by the ANCHOR'S FOOTPRINT (which
is what fixes the pin geometry), and let the composer fill them on the new board instead of
re-deriving an arrangement from first principles.

WHAT THIS IS NOT. It is not a claim that the reference board is optimal -- it is a claim that a
human expert's arrangement of the same part is a better starting point than a rule solver's, and
that claim is checkable: `servescheck` scores the fabricated board 36/82 satellites beyond
2.5 mm with 93.79 mm of total excess, which is the bar to beat and is nowhere near zero. A slot
is only ever a STARTING POSE; separate()/compact() still run, and every gate still judges the
result.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# How far from an anchor a part may be and still be part of its block's convention. Beyond this
# it is a neighbour that happened to land nearby, not a satellite the anchor's datasheet placed.
REACH_MM = 14.0


def snapshot(board: str) -> dict:
    bd = kicadlib.board_dir(board)
    p = bd / f"{board}.snapshot.json"
    if not p.exists():
        sys.exit(f"{board}: no snapshot ({p}). Run kicadsnap first.")
    return json.loads(p.read_text(encoding="utf-8"))


def rot_pt(x: float, y: float, deg: float) -> tuple[float, float]:
    r = math.radians(-deg)          # into the anchor's own frame
    c, s = math.cos(r), math.sin(r)
    return x * c - y * s, x * s + y * c


def role_of(shared: set[str], planes: set[str]) -> str:
    """What a satellite is TO its anchor, coarsely enough to match across boards.

    Two nets and one of them a plane is a decoupler; the other net names the rail it decouples,
    and that is the part of the role that transfers -- `+3V3` means the same thing on both
    boards while `GNSS_RXD` does not.
    """
    rails = sorted(n for n in shared if n in planes or n.startswith("+"))
    if len(shared) >= 2 and rails:
        sig = sorted(shared - set(rails))
        return f"decap:{rails[-1]}" if not sig else f"series:{rails[-1]}"
    return "signal"


def learn(src_board: str) -> dict:
    """Every anchor on the source board, with the slots its neighbours occupy.

    An anchor is any part with >= 8 pads -- an IC, a module or a connector, the things whose
    datasheets have a layout section. Slots are stored in the ANCHOR'S OWN FRAME (its rotation
    removed), so the template survives the anchor being turned on the new board.
    """
    snap = snapshot(src_board)
    comps = {c["des"]: c for c in snap["components"]}
    nc_p = kicadlib.board_dir(src_board) / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    planes = set((nc.get("plane") or {}).get("nets") or []) | {"GND"}

    out = {}
    for des, a in comps.items():
        if len(a.get("pads") or []) < 8:
            continue
        apads = {str(p["n"]): tuple(p["at_mm"]) for p in a["pads"]}
        anets = {p["net"] for p in a["pads"]}
        slots = []
        for d2, c in comps.items():
            if d2 == des or len(c.get("pads") or []) > 6:
                continue
            dx = c["at_mm"][0] - a["at_mm"][0]
            dy = c["at_mm"][1] - a["at_mm"][1]
            if math.hypot(dx, dy) > REACH_MM:
                continue
            shared = {p["net"] for p in c["pads"]} & anets
            shared = {n for n in shared if not n.startswith("unconnected-")}
            if not shared:
                continue                     # nearby, but nothing to do with this anchor
            # nearest anchor pad, and how far the satellite's own nearest pad is from it
            pin, ppos = min(apads.items(), key=lambda kv: math.hypot(kv[1][0] - c["at_mm"][0],
                                                                     kv[1][1] - c["at_mm"][1]))
            gap = min(math.hypot(p["at_mm"][0] - ppos[0], p["at_mm"][1] - ppos[1])
                      for p in c["pads"])
            lx, ly = rot_pt(dx, dy, a["rot"])
            slots.append({
                "ref": d2,
                "footprint": c["footprint_name"],
                "at_mm": [round(lx, 3), round(ly, 3)],
                "rot": round((c["rot"] - a["rot"]) % 360, 1),
                "near_pin": pin,
                "pin_net": a["pads"][0]["net"] if False else next(
                    (p["net"] for p in a["pads"] if str(p["n"]) == pin), ""),
                "role": role_of(shared, planes),
                "pad_gap_mm": round(gap, 3),
            })
        if not slots:
            continue
        slots.sort(key=lambda s: math.hypot(*s["at_mm"]))
        out[des] = {
            "anchor_ref": des,
            "anchor_footprint": a["footprint_name"],
            "anchor_value": a.get("value", ""),
            "slots": slots,
        }
    return {
        "_doc": f"Block placement conventions measured from {src_board}, a HUMAN placement of a "
                f"board that was fabricated. Slots are in the anchor's own frame (its rotation "
                f"removed) so they survive the anchor being turned. A slot is a STARTING POSE: "
                f"the composer still separates, compacts and gates the result.",
        "_source_board": src_board,
        "_reach_mm": REACH_MM,
        "templates": out,
    }


def standoff_of(tpl: dict) -> dict:
    """The convention, distilled: median pad-to-pad standoff per role, over every template.

    This is the number that transfers. Absolute offsets do not -- they are that standoff applied
    to the pins THAT board's plan happened to choose.
    """
    by_role: dict[str, list[float]] = {}
    for t in tpl["templates"].values():
        for sl in t["slots"]:
            by_role.setdefault(sl["role"].split(":")[0], []).append(sl["pad_gap_mm"])
    out = {}
    for role, xs in by_role.items():
        xs.sort()
        out[role] = round(xs[len(xs) // 2], 3)
    return out


def pin_slot(a: dict, pin: str, gap: float, fp_half: float) -> tuple[list[float], float] | None:
    """Where a satellite serving `pin` goes, by the human's rule: outward on the package's own
    edge normal, `gap` clear of the pad, rotated so the part faces the package.

    The edge normal comes from which side of the anchor the pad is on, measured from the anchor's
    pad cloud rather than assumed -- that works for a QFN, an SOP, a module and a header alike.
    """
    pads = {str(q["n"]): q["at_mm"] for q in a["pads"]}
    if pin not in pads:
        return None
    xs = [q["at_mm"][0] for q in a["pads"]]
    ys = [q["at_mm"][1] for q in a["pads"]]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    hw, hh = (max(xs) - min(xs)) / 2 or 1e-6, (max(ys) - min(ys)) / 2 or 1e-6
    px, py = pads[pin]
    # which edge: whichever normalised coordinate is the extreme one
    if abs((px - cx) / hw) >= abs((py - cy) / hh):
        nx, ny = (1.0 if px >= cx else -1.0), 0.0
        rot = 0.0                      # long axis across the normal, facing the package
    else:
        nx, ny = 0.0, (1.0 if py >= cy else -1.0)
        rot = 90.0
    d = gap + fp_half
    lx, ly = rot_pt(px - a["at_mm"][0] + nx * d, py - a["at_mm"][1] + ny * d, a["rot"])
    return [round(lx, 3), round(ly, 3)], round((rot - a["rot"]) % 360, 1)


def match(tpl: dict, tgt_board: str) -> dict:
    """Which of the target's blocks can be stamped from which template, and with what coverage."""
    snap = snapshot(tgt_board)
    comps = {c["des"]: c for c in snap["components"]}
    bd = kicadlib.board_dir(tgt_board)
    plan = json.loads((bd / "pcbplan.json").read_text(encoding="utf-8"))
    nc_p = bd / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    planes = set((nc.get("plane") or {}).get("nets") or []) | {"GND"}

    by_fp = {}
    for t in tpl["templates"].values():
        by_fp.setdefault(t["anchor_footprint"], t)
    stand = standoff_of(tpl)
    print("  measured standoff (pad to pad, median): "
          + ", ".join(f"{k} {v} mm" for k, v in sorted(stand.items())))

    out = {}
    for b in plan["blocks"]:
        anchor = b["anchor"]
        a = comps.get(anchor)
        if not a:
            continue
        t = by_fp.get(a["footprint_name"])
        if not t:
            continue
        anets = {p["net"] for p in a["pads"]}
        by_pin = {}
        for sl in t["slots"]:
            by_pin.setdefault(sl["near_pin"], sl)
        free = list(t["slots"])
        taken, miss = {}, []
        for q in b["parts"]:
            c = comps.get(q["id"])
            if not c:
                continue
            shared = {p["net"] for p in c["pads"]} & anets
            shared = {n for n in shared if not n.startswith("unconnected-")}
            role = role_of(shared, planes)
            served = (q.get("serves") or "").split(".", 1)
            pin = served[1] if len(served) == 2 and served[0] == anchor else None

            # 1. the human's own slot for THIS pin -- more information than the rule
            if pin and pin in by_pin and by_pin[pin]["footprint"] == c["footprint_name"]:
                sl = by_pin.pop(pin)
                if sl in free:
                    free.remove(sl)
                taken[q["id"]] = {**sl, "how": "human slot for the same pin"}
                continue

            # 2. the CONVENTION applied to this part's own pin: the standoff the human used,
            # outward on the package's edge normal. This is what actually transfers.
            if pin:
                pw = [p["at_mm"] for p in c["pads"]]
                half = max((max(x for x, _ in pw) - min(x for x, _ in pw)),
                           (max(y for _, y in pw) - min(y for _, y in pw))) / 2 if pw else 0.5
                got = pin_slot(a, pin, stand.get(role.split(":")[0], 2.0), half)
                if got:
                    at, rot = got
                    taken[q["id"]] = {"at_mm": at, "rot": rot, "ref": f"rule@{anchor}.{pin}",
                                      "role": role, "near_pin": pin,
                                      "pad_gap_mm": stand.get(role.split(":")[0], 2.0),
                                      "how": "human standoff, this part's own pin"}
                    continue

            # 3. no `serves` to work from: fall back to a free slot of the same footprint
            cands = [s for s in free if s["footprint"] == c["footprint_name"]]
            if not cands:
                miss.append((q["id"], c["footprint_name"], "no serves, and no slot with this footprint"))
                continue
            same_role = [s for s in cands if s["role"] == role]
            pick = (same_role or cands)[0]
            free.remove(pick)
            taken[q["id"]] = {**pick, "how": "free slot of the same footprint"}
        out[b["name"]] = {
            "anchor": anchor,
            "template_from": t["anchor_ref"],
            "anchor_footprint": t["anchor_footprint"],
            "placed": {k: {"at_mm": v["at_mm"], "rot": v["rot"], "from_ref": v["ref"],
                           "role": v["role"], "pad_gap_mm": v["pad_gap_mm"],
                           "how": v.get("how", "")}
                       for k, v in taken.items()},
            "unmatched": miss,
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("learn", help="measure a human board and match it onto another")
    lp.add_argument("--from", dest="src", required=True)
    lp.add_argument("--to", dest="tgt")
    lp.add_argument("--write", action="store_true", help="write boards/<to>/block-templates.json")
    sp = sub.add_parser("show", help="print one anchor's learned slots")
    sp.add_argument("--board", required=True)
    sp.add_argument("--anchor", required=True)
    a = ap.parse_args()

    if a.cmd == "show":
        tpl = learn(a.board)
        t = tpl["templates"].get(a.anchor)
        if not t:
            sys.exit(f"{a.board}: no template for {a.anchor} "
                     f"(have: {', '.join(sorted(tpl['templates'])[:20])})")
        print(f"{a.anchor}  {t['anchor_footprint']}  {t['anchor_value']}")
        print(f"{'part':<8} {'footprint':<24} {'dx':>7} {'dy':>7} {'rot':>5} {'pin':>5} "
              f"{'gap':>6}  role")
        for s in t["slots"]:
            print(f"{s['ref']:<8} {s['footprint'][:24]:<24} {s['at_mm'][0]:>7.2f} "
                  f"{s['at_mm'][1]:>7.2f} {s['rot']:>5.0f} {s['near_pin']:>5} "
                  f"{s['pad_gap_mm']:>6.2f}  {s['role']}")
        print(f"\n{len(t['slots'])} slot(s) within {REACH_MM} mm")
        return 0

    tpl = learn(a.src)
    print(f"learned {len(tpl['templates'])} anchor template(s) from {a.src} "
          f"({sum(len(t['slots']) for t in tpl['templates'].values())} slots)")
    if not a.tgt:
        return 0
    m = match(tpl, a.tgt)
    tot_p = tot_m = 0
    for name, r in sorted(m.items()):
        tot_p += len(r["placed"])
        tot_m += len(r["unmatched"])
        print(f"  {name:<16} anchor {r['anchor']:<6} <- {r['template_from']:<6} "
              f"{len(r['placed']):>3} slot(s) matched, {len(r['unmatched'])} unmatched")
        for ref, fp, why in r["unmatched"][:3]:
            print(f"      {ref:<8} {fp[:28]:<28} {why}")
    print(f"{tot_p} satellite(s) take a human-placed slot, {tot_m} do not")
    if a.write:
        out = kicadlib.board_dir(a.tgt) / "block-templates.json"
        out.write_text(json.dumps({**tpl, "matched": m}, indent=1), encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
