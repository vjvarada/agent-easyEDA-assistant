"""Rotate a component's 3D model relative to its footprint.

    python model3drot.py U2            # show the current transform
    python model3drot.py U2 270        # rotate the model 90 deg clockwise
    python model3drot.py U2 0          # put it back

Why this is needed: syncing the LCSC recommended device brings the vendor's 3D
model, but keeping an EAGLE footprint keeps EAGLE's axis convention. The model
is built for the vendor's footprint, so it lands turned. Measured on U2
(W25Q128JVSIQ): the official footprint's pads span 3.81 x 7.06 mm, the EAGLE
one 7.19 x 3.81 -- the same land, 90 degrees apart, and the model transform is
byte-identical on both. So the model is right and only its orientation is not.

This is cosmetic. The 3D view never reaches JLCPCB: the CPL carries only
Mid X/Y (computed from pad geometry, so an off-centre EAGLE origin does not
leak) and Rotation. Fix it to make the 3D view trustworthy for review, not to
change what gets manufactured.

The "3D Model Transform" property is nine comma-separated numbers, three
triples:

    sizeX, sizeY, sizeZ,  rotX, rotY, rotZ,  offX, offY, offZ
      0      1      2       3     4     5      6     7     8

sizes and offsets are in mil, rotations in degrees. Evidence for the decode:
FL1's sizes are 79.527, 47.244 mil = 2.02 x 1.20 mm against a model named
L2.0-W1.2; and M1's offsets end 0.002, 31.498, 0 -- 31.498 mil = 0.8 mm, the
exact origin offset measured on its DFN-8 land when padland was written.

NOTE the sizes at indices 0-1 are DESCRIPTIVE, not prescriptive. Swapping them
persists and changes nothing on screen -- verified against the render. Only the
rotation fields do anything.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import DOC_PCB, ensure_doc, exj  # noqa: E402

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))
KEY = "3D Model Transform"
ROT_Z = 5
MIL = 39.3700787


def docs() -> dict:
    cfg = STATE / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first")
    return json.loads(cfg.read_text(encoding="utf-8"))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    des = sys.argv[1]
    deg = sys.argv[2] if len(sys.argv) > 2 else None

    d = docs()
    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    cur = exj("""
    const want = %s;
    for (const id of await eda.pcb_PrimitiveComponent.getAllPrimitiveId()) {
      const c = await eda.pcb_PrimitiveComponent.get(id);
      if (!c || String(c.designator||'') !== want) continue;
      const op = c.otherProperty || {};
      return JSON.stringify({id:c.primitiveId,
        title:String(op['3D Model Title']||''),
        xform:String(op['3D Model Transform']||'')});
    }
    return JSON.stringify({miss:true});
    """ % json.dumps(des), timeout=400)

    if cur.get("miss"):
        raise SystemExit(f"no PCB component {des!r}")
    if not cur["xform"]:
        raise SystemExit(f"{des} has no {KEY!r} -- nothing to rotate")

    p = cur["xform"].split(",")
    if len(p) != 9:
        raise SystemExit(
            f"expected 9 fields in {KEY}, got {len(p)}: {cur['xform']!r}. "
            f"The format is not what this tool assumes -- stopping.")

    print(f"{des}  {cur['title']}")
    print(f"  transform  {cur['xform']}")
    print(f"  size       {float(p[0])/MIL:.2f} x {float(p[1])/MIL:.2f} mm")
    print(f"  rotation   X={p[3]} Y={p[4]} Z={p[5]}")
    print(f"  offset     {p[6]}, {p[7]}, {p[8]} mil")

    if deg is None:
        print("\npass a Z rotation in degrees to change it "
              "(270 = 90 clockwise seen from the top)")
        return

    p[ROT_Z] = str(float(deg) % 360)
    new = ",".join(p)
    r = exj("""
    const id = %s, val = %s;
    const c = await eda.pcb_PrimitiveComponent.get(id);
    const op = Object.assign({}, c.otherProperty || {});
    op[%s] = val;
    await eda.pcb_PrimitiveComponent.modify(id, {otherProperty: op});
    const a = await eda.pcb_PrimitiveComponent.get(id);
    return JSON.stringify({got: String((a.otherProperty||{})[%s]||'')});
    """ % (json.dumps(cur["id"]), json.dumps(new), json.dumps(KEY),
           json.dumps(KEY)), timeout=300)

    print(f"\n  wrote      {new}")
    print(f"  read back  {r['got']}")
    if r["got"] != new:
        raise SystemExit("did NOT persist -- the write was rejected")
    print("\npersisted. Nothing is saved -- look at the 3D view, then Ctrl+S.")


if __name__ == "__main__":
    main()
