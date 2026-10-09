"""Emit a board's pinmap.json from the measured symbol-metrics cache.

`resolve_pins.py` turns pin-NAME refs in plan.json into pin NUMBERS, and it
reads pinmap.json: {lcsc: {name, bbox, pins: [[number, name, x, y], ...],
pindirs}}. That is a pure reshape of what `schlayout.py --measure` already
cached -- the cache stores `pins` as {number: [x, y]} and `pinnames` as
{number: name} -- so this needs no bridge and no live document.

Only the codes a given plan actually uses are emitted, which keeps the file a
readable record of that board rather than a dump of every part ever measured.

    python .claude/scripts/pinmap.py --board stratos2-comms
    python .claude/scripts/pinmap.py boards/<b>/plan.json -o boards/<b>/pinmap.json
"""
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
CACHE = HERE / "cache" / "symbol-metrics.json"
ROOT = HERE.parent.parent


def build(plan: dict, cache: dict) -> tuple[dict, list[str]]:
    codes = sorted({p["lcsc"] for b in plan["blocks"] for p in b["parts"] if p.get("lcsc")})
    out, missing = {}, []
    for c in codes:
        e = cache.get(c)
        if e is None:
            missing.append(c)
            continue
        names = e.get("pinnames") or {}
        # sort numerically where possible so the file reads like the datasheet
        def key(n):
            return (0, int(n)) if str(n).isdigit() else (1, str(n))
        out[c] = {
            "name": e.get("name", c),
            "bbox": e.get("bbox"),
            "pins": [[n, names.get(n, n), e["pins"][n][0], e["pins"][n][1]]
                     for n in sorted(e["pins"], key=key)],
            "pindirs": e.get("pindirs", {}),
        }
    return out, missing


def main(argv):
    args = [a for a in argv[1:]]
    if "--board" in args:
        board = args[args.index("--board") + 1]
        plan_path = ROOT / "boards" / board / "plan.json"
        out_path = ROOT / "boards" / board / "pinmap.json"
    else:
        pos = [a for a in args if not a.startswith("-")]
        if not pos:
            print(__doc__)
            return 2
        plan_path = pathlib.Path(pos[0])
        out_path = (pathlib.Path(args[args.index("-o") + 1]) if "-o" in args
                    else plan_path.parent / "pinmap.json")

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    pm, missing = build(plan, cache)
    if missing:
        print(f"NOT MEASURED ({len(missing)}) -- run schlayout.py <plan> --measure first:")
        for c in missing:
            print(f"  {c}")
        return 1
    out_path.write_text(json.dumps(pm, indent=1) + "\n", encoding="utf-8")
    named = sum(1 for v in pm.values() if any(p[0] != p[1] for p in v["pins"]))
    print(f"{out_path.relative_to(ROOT) if out_path.is_relative_to(ROOT) else out_path}: "
          f"{len(pm)} devices, {sum(len(v['pins']) for v in pm.values())} pins "
          f"({named} device(s) carry real pin names)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
