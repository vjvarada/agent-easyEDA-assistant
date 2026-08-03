"""Resolve plan.json pin-NAME refs -> pin NUMBERS against pinmap.json.

Reads boards/stratos2-avionics/plan.json (refs like "U2.CSB1" or "J1.17";
numeric refs match pinNumber directly) and pinmap.json (live symbol dump:
{lcsc: {pins: [[number, name, x, y], ...]}}), writes plan.resolved.json with
every ref rewritten to ID.PINNUMBER. A name matching several pins (MS5611 has
CSB on 4 AND 5, MAX-M10S has 3x GND, Pico 2W 8x GND) expands to ALL of them —
that is the correct netlist meaning. Fails loudly listing every unresolved ref.

Matching, in order: exact pinNumber -> exact/normalized pinName -> normalized
token of pinName split on '/', then '_' ('SDA/SPI_SDI' tokens: SDA, SPI_SDI,
SPI, SDI; 'GND_AGND': GND, AGND). Normalization strips #_.()/- and uppercases,
so '#CS'=='CS', 'INTSQW'=='INT_SQW'. Explicit ALIASES win over everything.
"""
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
ALIASES = {
    ("J2", "CLK"): ["5"],       # symbol typo: pin 5 is named 'CLX'
}

def norm(s):
    return re.sub(r"[#_.()\/\-]", "", s).upper()

def tokens(name):
    out = {name}
    for a in name.split("/"):
        out.add(a)
        out.update(a.split("_"))
    return {t for t in out if t}

def main():
    plan = json.loads((HERE / "plan.json").read_text())
    pinmap = json.loads((HERE / "pinmap.json").read_text())
    lcsc_of = {pt["id"]: pt["lcsc"] for b in plan["blocks"] for pt in b["parts"]}

    errs, resolved_nets = [], []
    for net in plan["nets"]:
        new_pins = []
        for ref in net["pins"]:
            pid, _, pname = ref.partition(".")
            pins = pinmap[lcsc_of[pid]]["pins"]
            if (pid, pname) in ALIASES:
                hits = ALIASES[(pid, pname)]
            else:
                hits = [p[0] for p in pins if p[0] == pname]          # number
                if not hits:
                    hits = [p[0] for p in pins if norm(p[1]) == norm(pname)]
                if not hits:
                    hits = [p[0] for p in pins
                            if norm(pname) in {norm(t) for t in tokens(p[1])}]
            if not hits:
                errs.append(f"{net['name']}: {ref} (have: "
                            + ", ".join(f"{p[0]}={p[1]}" for p in pins) + ")")
            new_pins += [f"{pid}.{h}" for h in hits]
        n = dict(net)
        n["pins"] = new_pins
        resolved_nets.append(n)

    if errs:
        sys.exit("UNRESOLVED REFS:\n  " + "\n  ".join(errs))

    out = dict(plan)
    out["nets"] = resolved_nets
    out["_pin_refs"] = "numbers (resolved from names by resolve_pins.py)"
    (HERE / "plan.resolved.json").write_text(json.dumps(out, indent=1))
    total = sum(len(n["pins"]) for n in resolved_nets)
    print(f"resolved OK -> plan.resolved.json ({len(resolved_nets)} nets, "
          f"{total} pin refs)")
    # expansion report: refs that fanned out to >1 pin (sanity-check these)
    for net, old in ((n, o) for n, rn in zip(plan["nets"], resolved_nets)
                     for o in n["pins"] if False):
        pass
    for old_net, new_net in zip(plan["nets"], resolved_nets):
        for ref in old_net["pins"]:
            pid, _, pname = ref.partition(".")
            cnt = sum(1 for r in new_net["pins"] if r.startswith(pid + "."))
        # per-ref expansion detail only for multi-hit names:
    multi = []
    for old_net in plan["nets"]:
        for ref in old_net["pins"]:
            pid, _, pname = ref.partition(".")
            pins = pinmap[lcsc_of[pid]]["pins"]
            if (pid, pname) in ALIASES:
                continue
            hits = ([p[0] for p in pins if p[0] == pname]
                    or [p[0] for p in pins if norm(p[1]) == norm(pname)]
                    or [p[0] for p in pins
                        if norm(pname) in {norm(t) for t in tokens(p[1])}])
            if len(hits) > 1:
                multi.append(f"{ref} -> pins {','.join(hits)} ({old_net['name']})")
    if multi:
        print("multi-pin expansions:")
        for m in multi:
            print("  ", m)

if __name__ == "__main__":
    main()
