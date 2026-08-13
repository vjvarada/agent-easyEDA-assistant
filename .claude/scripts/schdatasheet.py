#!/usr/bin/env python3
"""schdatasheet.py - fill each component's Datasheet property on the live schematic.

EasyEDA gives every component a `Datasheet` attribute and leaves it empty. The
board's datasheet database already knows the vendor URL for each LCSC code, so
this writes it onto the sheet: open a part's properties in EasyEDA and the link
is there, no lookup and no side file.

    python .claude/scripts/schdatasheet.py --board stratos2-avionics           # dry run
    python .claude/scripts/schdatasheet.py --board stratos2-avionics --apply   # write
    python .claude/scripts/schdatasheet.py --board stratos2-avionics --verify  # read back

DRY RUN IS THE DEFAULT because this mutates the live document. `--apply`
checkpoints first (POST :3737/api/checkpoint) so one call rolls the sheet back.

The LCSC code is read from each component's own `Supplier Part` attribute rather
than from plan.json -- the sheet is the thing being modified, so it should also be
the thing that says which part it holds. A component whose code is absent from
sources.json is reported and skipped, never guessed.

RE-RUN AFTER EVERY REGENERATE. schgen does not set this attribute (0 mentions),
and schsync does not model it -- verified 2026-08-07: after writing 89 links,
`schwatch once` still reported *in sync with baseline*. So the links neither block
a regenerate nor survive one; `schgen` wipes the sheet and redraws it without
them. `--apply` is idempotent (a second run reports "already correct: 89, to
set: 0"), so re-running it is the cheap fix until schgen carries the attribute
itself.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import edabridge  # noqa: E402

ROOT = HERE.parent.parent
BOARDS = ROOT / "boards"
PREVIEW = "http://localhost:3737"

# Read designator + LCSC code + the Datasheet attribute's id, in ONE bridge call:
# the loop runs inside the app, so 101 components cost one round trip.
READ_JS = """
const cs = await eda.sch_PrimitiveComponent.getAll();
const out = [];
for (const c of (cs || [])) {
  if (!c.designator || String(c.subPartName || "") === "pid8a0e77bacb214e") continue;
  const at = await eda.sch_PrimitiveAttribute.getAll(c.primitiveId);
  const ds = (at || []).find(a => a.key === "Datasheet");
  const sp = (at || []).find(a => a.key === "Supplier Part");
  if (!ds) continue;
  out.push([c.designator, (sp && sp.value) || "", ds.primitiveId,
            String(ds.value || "")].join("\\u0001"));
}
return out;
"""


def hw_dir(board: str) -> Path:
    real = (BOARDS / board).resolve()
    for parent in real.parents:
        if parent.name == "hardware":
            return parent
    return real


def load_urls(board: str) -> dict:
    src = hw_dir(board) / "datasheets" / "sources.json"
    if not src.exists():
        sys.exit(f"no datasheet database at {src}\n"
                 f"build it first: python .claude/scripts/dsdb.py build --board {board}")
    data = json.loads(src.read_text(encoding="utf-8"))
    return {code: url for code, (_slug, _label, url) in data.get("parts", {}).items() if url}


def read_live() -> list[dict]:
    rows = edabridge.ex(READ_JS, timeout=120)
    out = []
    for r in rows or []:
        des, lcsc, attr_id, value = r.split("")
        out.append({"des": des, "lcsc": lcsc, "attr": attr_id, "value": value})
    return out


def checkpoint(note: str) -> bool:
    try:
        req = urllib.request.Request(
            f"{PREVIEW}/api/checkpoint",
            data=json.dumps({"note": note}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            json.loads(r.read())
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  checkpoint FAILED ({type(e).__name__}: {e})")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true", help="write to the live sheet")
    ap.add_argument("--verify", action="store_true", help="read back only")
    ap.add_argument("--force", action="store_true",
                    help="overwrite a Datasheet value that is already set")
    a = ap.parse_args()

    urls = load_urls(a.board)
    edabridge.preflight()
    live = read_live()
    if not live:
        sys.exit("no components with a Datasheet attribute on the active sheet")

    todo, already, unknown = [], [], []
    for c in live:
        want = urls.get(c["lcsc"])
        if not want:
            unknown.append(c)
        elif c["value"] == want:
            already.append(c)
        elif c["value"] and not a.force:
            already.append(c)          # set to something else; leave it, --force to replace
        else:
            todo.append({**c, "url": want})

    print(f"{a.board}: {len(live)} components on the sheet")
    print(f"  already correct : {len(already)}")
    print(f"  to set          : {len(todo)}")
    print(f"  no URL known    : {len(unknown)}")
    if unknown:
        for c in unknown:
            print(f"      {c['des']:10} {c['lcsc'] or '(no Supplier Part)'}")
        print("    (add a URL by hand in datasheets/sources.json; never guessed here)")

    if a.verify:
        bad = [c for c in live if c["lcsc"] in urls and c["value"] != urls[c["lcsc"]]]
        print(f"\nverify: {len(live) - len(bad)}/{len(live)} carry the expected URL")
        for c in bad[:10]:
            print(f"  {c['des']:10} has {c['value'][:48] or '(empty)'!r}")
        return 1 if bad else 0

    if not a.apply:
        for c in todo[:6]:
            print(f"    {c['des']:10} {c['lcsc']:12} -> {c['url'][:64]}")
        if len(todo) > 6:
            print(f"    ... and {len(todo) - 6} more")
        print("\ndry run - nothing written. Re-run with --apply")
        return 0

    if not todo:
        print("\nnothing to do")
        return 0

    print(f"\ncheckpointing before mutation")
    if not checkpoint(f"before schdatasheet --apply ({len(todo)} Datasheet links)"):
        print("  refusing to mutate without a checkpoint (start the preview server, "
              "or re-run once /api/checkpoint answers)")
        return 1

    payload = json.dumps([[c["attr"], c["url"]] for c in todo])
    js = (f"const rows = {payload}; let ok = 0, fail = 0;\n"
          "for (const [id, url] of rows) {\n"
          "  try { const r = await eda.sch_PrimitiveAttribute.modify(id, {value: url});\n"
          "        if (r) ok++; else fail++; }\n"
          "  catch (e) { fail++; }\n"
          "}\nreturn {ok, fail};")
    res = edabridge.ex(js, timeout=180)
    print(f"  modify: ok={res.get('ok')} fail={res.get('fail')}")

    after = read_live()
    good = sum(1 for c in after if c["lcsc"] in urls and c["value"] == urls[c["lcsc"]])
    total = sum(1 for c in after if c["lcsc"] in urls)
    print(f"  read-back: {good}/{total} components carry the expected URL")
    return 0 if good == total else 1


if __name__ == "__main__":
    sys.exit(main())
