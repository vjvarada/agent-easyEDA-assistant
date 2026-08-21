"""Re-link PCB components to a REDRAWN schematic by designator.

A full schgen redraw regenerates every schematic uniqueId, so the next
"Update PCB from Schematic" treats every existing PCB component as an orphan:
it re-places all unlocked parts off-board and strips locks (verified 2026-08;
memory: never-import-changes-after-a-redraw). This tool repairs the link the
safe way BEFORE the import:

  1. read designator -> uniqueId from the LIVE schematic (all pages),
  2. write those uniqueIds onto the matching PCB components (by designator),
  3. report parts only on one side (those are the real adds/deletes the
     import should perform).

After this, importChanges matches everything by uniqueId again: existing
parts get property updates only, positions and locks survive, and only the
reported schematic-only parts are newly created.

Usage: python .claude/scripts/uidsync.py [--pcb-uuid UUID] [--sch-uuid UUID]
(defaults: stratos2-avionics rev B docs)
"""
import argparse
import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from edabridge import ex, exj, preflight  # noqa: E402

SCH_UUID = "d08d12109fb2949e"
PCB_UUID = "8c2df986414225b8"


def activate(uuid: str, want_type: int):
    r = exj(f"""
const tab = await eda.dmt_EditorControl.openDocument({json.dumps(uuid)});
await eda.dmt_EditorControl.activateDocument(tab).catch(e=>null);
await new Promise(r=>setTimeout(r, 1500));
const c = await eda.dmt_SelectControl.getCurrentDocumentInfo();
return {{type: c.documentType, uuid: c.uuid}};
""", timeout=90)
    if not r or r.get("type") != want_type:
        sys.exit(f"could not activate doc {uuid} (got {r})")


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--sch-uuid", default=SCH_UUID)
    p.add_argument("--pcb-uuid", default=PCB_UUID)
    p.add_argument("--dry", action="store_true", help="report only, no writes")
    args = p.parse_args(argv)
    preflight()

    activate(args.sch_uuid, 1)
    sch = exj("""
const out = {};
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c || !c.designator) continue;
  out[c.designator] = c.uniqueId || null;
}
return out;""", timeout=300) or {}
    missing_uid = [d for d, u in sch.items() if not u]
    if missing_uid:
        sys.exit(f"schematic parts with no uniqueId: {missing_uid[:10]} "
                 "(marker glyphs leak in? filter upstream)")
    print(f"schematic: {len(sch)} parts")

    activate(args.pcb_uuid, 3)
    pcb = exj("""
const out = [];
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || !c.designator) continue;
  out.push({pid: id, des: c.designator, uid: c.uniqueId || null});
}
return out;""", timeout=300) or []
    print(f"pcb: {len(pcb)} parts")

    pcb_by_des = {c["des"]: c for c in pcb}
    dup = len(pcb) - len(pcb_by_des)
    if dup:
        sys.exit(f"{dup} duplicate designator(s) on the PCB -- fix first")

    sch_only = sorted(set(sch) - set(pcb_by_des))
    pcb_only = sorted(set(pcb_by_des) - set(sch))
    to_fix = [(d, pcb_by_des[d]["pid"], sch[d]) for d in sch
              if d in pcb_by_des and pcb_by_des[d]["uid"] != sch[d]]
    print(f"schematic-only (import will CREATE): {sch_only or '-'}")
    print(f"pcb-only (import may DELETE):        {pcb_only or '-'}")
    print(f"uniqueId rewrites needed:            {len(to_fix)}")
    if args.dry or not to_fix:
        return

    for i in range(0, len(to_fix), 40):
        chunk = to_fix[i:i + 40]
        ex("""
const jobs = %s;
for (const [des, pid, uid] of jobs) {
  await eda.pcb_PrimitiveComponent.modify(pid, {uniqueId: uid});
}
return jobs.length;""" % json.dumps(chunk), timeout=300)

    # writes lie: read back
    back = exj("""
const out = {};
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (c && c.designator) out[c.designator] = c.uniqueId || null;
}
return out;""", timeout=300) or {}
    bad = [d for d, _pid, uid in to_fix if back.get(d) != uid]
    if bad:
        sys.exit(f"READ-BACK FAILED for {len(bad)}: {bad[:10]}")
    print(f"rewrote + verified {len(to_fix)} uniqueIds. "
          "Now run importChanges (Update PCB from Schematic) + Apply Changes.")


if __name__ == "__main__":
    main(sys.argv[1:])
