#!/usr/bin/env python3
"""rules.py -- compact lookup over the design-rules index.

The knowledge/ SOPs hold every placement/routing/schematic/circuit rule this
repo has earned, but they are prose: retrieving "what do I owe a CAN
transceiver" costs reading a 200-line file. knowledge/rules-index.json is the
compiled, machine-readable index (id, one-sentence rule, APPLIES-WHEN, exact
numbers, source anchor, which gate enforces it, myth flag); this tool is the
edaapi.py-style query front end.

Usage:
    python .claude/scripts/rules.py can              # search everything
    python .claude/scripts/rules.py -d placement esd # search one domain
    python .claude/scripts/rules.py --myths          # rules NOT to enforce
    python .claude/scripts/rules.py --manual         # rules no gate enforces
    python .claude/scripts/rules.py --id PWR-BACKFEED  # exact id
    python .claude/scripts/rules.py --stats          # per-domain counts
    python .claude/scripts/rules.py --disputed       # open owner decisions

Search matches id, rule text, applies_when, source and the dispute note,
case-insensitive; all terms must hit (AND). Output is one block per rule,
~4 lines. A rule carrying a `disputed` field is one an external source or
another rule contradicts (knowledge/sota-gap-analysis-2026-11.md §6): it is
FLAGGED, not resolved -- apply it only after the owner decides.
"""
from __future__ import annotations

import json
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

INDEX = pathlib.Path(__file__).resolve().parent.parent.parent \
    / "knowledge" / "rules-index.json"


def load() -> list[dict]:
    if not INDEX.is_file():
        sys.exit(f"no index at {INDEX} -- regenerate it (see its 'generated' "
                 "sibling docs; it is compiled from the knowledge/ SOPs)")
    return json.loads(INDEX.read_text(encoding="utf-8"))["rules"]


def show(r: dict) -> None:
    tags = []
    if r.get("myth"):
        tags.append("MYTH-DO-NOT-ENFORCE")
    if r.get("disputed"):
        tags.append("DISPUTED")
    enf = r.get("enforcement") or "MANUAL"
    print(f"[{r['id']}] ({r['domain']}{', ' + ', '.join(tags) if tags else ''})")
    print(f"  {r['rule']}")
    when = r.get("applies_when") or "always"
    if when != "always":
        print(f"  when: {when}")
    if r.get("numbers"):
        print(f"  numbers: {r['numbers']}")
    print(f"  source: {r['source']}   enforced-by: {enf}")
    if r.get("disputed"):
        print(f"  DISPUTED: {r['disputed']}")


def is_manual(r: dict) -> bool:
    """No gate enforces it. "MANUAL (pourlint planned)" is still MANUAL: a
    planned gate enforces nothing. Exact-string matching counted those 9 rules
    as tool-enforced, and --stats then subtracted the 7 myths whose enforcement
    string is not "MANUAL" a second time (146 printed, 153 real; 2026-11-28)."""
    enf = (r.get("enforcement") or "MANUAL").strip().upper()
    return enf.startswith("MANUAL")


def main(argv: list[str]) -> int:
    rules = load()
    if "--stats" in argv:
        from collections import Counter
        dom = Counter(r["domain"] for r in rules)
        myth = sum(1 for r in rules if r.get("myth"))
        manual = sum(1 for r in rules if not r.get("myth") and is_manual(r))
        enf = len(rules) - myth - manual
        print(f"{len(rules)} rule(s): "
              + ", ".join(f"{k} {v}" for k, v in sorted(dom.items())))
        disp = sum(1 for r in rules if r.get("disputed"))
        print(f"  {enf} tool-enforced (fully or partly), {manual} manual, "
              f"{myth} myths (do NOT enforce), {disp} disputed (owner "
              "decision pending)")
        return 0

    picked = rules
    if "--myths" in argv:
        picked = [r for r in picked if r.get("myth")]
    if "--disputed" in argv:
        picked = [r for r in picked if r.get("disputed")]
    if "--manual" in argv:
        picked = [r for r in picked if is_manual(r) and not r.get("myth")]
    if "--id" in argv:
        want = argv[argv.index("--id") + 1].lower()
        picked = [r for r in picked if r["id"].lower() == want]
    if "-d" in argv:
        dom = argv[argv.index("-d") + 1].lower()
        picked = [r for r in picked if r["domain"] == dom]

    # NB: split each argument on whitespace too, so a QUOTED phrase behaves the
    # same as separate words. Without this, rules.py "keep-out layer" searched for
    # that literal substring and answered "no rule matches" for a rule that is
    # present -- and a retrieval tool that denies a rule exists is worse than no
    # tool at all, because the next agent re-derives it (2026-09-22).
    terms = [w.lower() for a in argv[1:]
             if not a.startswith("-")
             and a not in (argv[argv.index("--id") + 1] if "--id" in argv else "",
                           argv[argv.index("-d") + 1] if "-d" in argv else "")
             for w in a.split()]
    if terms:
        def hit(r: dict) -> bool:
            hay = " ".join([r["id"], r["rule"], r.get("applies_when") or "",
                            r.get("source") or "",
                            r.get("disputed") or ""]).lower()
            return all(t in hay for t in terms)
        picked = [r for r in picked if hit(r)]

    if not picked:
        print("no rule matches -- try fewer terms, or --stats")
        return 1
    for r in picked:
        show(r)
        print()
    print(f"{len(picked)} rule(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
