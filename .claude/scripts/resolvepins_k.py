#!/usr/bin/env python3
"""resolvepins_k.py -- plan.json pin-NAME refs -> pin NUMBERS, against the board's own KiCad
symbols (the metrics cache `pinnames`), so a plan written with datasheet names ("U2.CSB1",
"U1.IOVDD") compiles on the KiCad chain without the EasyEDA live symbol dump.

    python resolvepins_k.py --board <b>            # report only
    python resolvepins_k.py --board <b> --write    # rewrite boards/<b>/plan.json in place (a .names.json backup is kept)

Rules (the same as the Stratos EasyEDA-era resolve_pins.py, whose pinmap.json went stale):
numeric refs match a pin number directly; otherwise exact/normalised pin name, then a
normalised token of the name split on '/' then '_' ('SDA/SPI_SDI' -> SDA, SPI_SDI, SPI, SDI).
Normalisation strips #_.()/- and uppercases ('#CS' == 'CS', 'INTSQW' == 'INT_SQW'). A name
matching SEVERAL pins expands to all of them (three GND pins) -- that is the netlist meaning.
Every unresolved ref is listed and the exit code is 1; nothing is written on any error.
`_pin_refs` in the plan is set to "numbers (resolved by resolvepins_k)".
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicadboard as kb  # noqa: E402
import kicadlib  # noqa: E402


def norm(s: str) -> str:
    return re.sub(r"[#_.()\/\-]", "", s).upper()


def tokens(name: str) -> set[str]:
    out = {name}
    for a in name.split("/"):
        out.add(a)
        out.update(a.split("_"))
    return {t for t in out if t}


def resolve(plan: dict, cache: dict, aliases: dict | None = None) -> tuple[dict, list[str], int]:
    aliases = dict(aliases or {})
    for k, v in (plan.get("_pin_aliases") or {}).items():   # {"J2.CLK": "5", "D_BENCH.K": ["2"]}: a symbol typo or a numeric-only symbol
        pid, _, pin = k.partition(".")
        aliases[(pid, pin)] = [v] if isinstance(v, str) else list(v)
    lcsc_of = {pt["id"]: pt["lcsc"] for b in plan["blocks"] for pt in b.get("parts", [])}
    errs, changed = [], 0
    out = json.loads(json.dumps(plan))
    for net in out.get("nets", []):
        new_pins = []
        for ref in net.get("pins", []):
            pid, _, pin = ref.partition(".")
            code = lcsc_of.get(pid)
            entry = cache.get(code or "")
            if entry is None:
                errs.append(f"{ref}: part {pid} ({code}) has no symbol metrics -- run kicadlib fetch/metrics")
                new_pins.append(ref)
                continue
            names = entry.get("pinnames") or {}
            numbers = set(entry.get("pins") or {})
            if pin in numbers:
                new_pins.append(ref)
                continue
            if (pid, pin) in aliases:
                hits = list(aliases[(pid, pin)])
            else:
                hits = [n for n, nm in names.items() if nm == pin or norm(nm) == norm(pin)]
                if not hits:
                    hits = [n for n, nm in names.items() if norm(pin) in {norm(t) for t in tokens(nm)}]
            if not hits:
                errs.append(f"{ref}: no pin named {pin!r} on {code} (names: {sorted(set(names.values()))[:12]}...)")
                new_pins.append(ref)
                continue
            for n in sorted(hits, key=lambda s: (len(s), s)):
                new_pins.append(f"{pid}.{n}")
            changed += 1
        net["pins"] = list(dict.fromkeys(new_pins))
    out["_pin_refs"] = "numbers (resolved by resolvepins_k)"
    return out, errs, changed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    p = kb.paths(a.board)
    plan_p = p["dir"] / "plan.json"
    plan = json.loads(plan_p.read_text(encoding="utf-8"))
    cache_p = kicadlib.CACHE_DIR / "symbol-metrics.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    out, errs, changed = resolve(plan, cache)
    print(f"{changed} named ref(s) resolved; {len(errs)} unresolved")
    for e in errs[:40]:
        print("  -", e)
    if errs:
        return 1
    if a.write:
        (p["dir"] / "plan.names.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
        plan_p.write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(f"wrote {plan_p} (names kept in plan.names.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
