#!/usr/bin/env python3
"""mfgexport_k.py -- one-command manufacturing export of a KiCad board: JLCPCB Gerber zip
(+ Excellon drill), JLCPCB assembly BOM and CPL, all from `kicad-cli`, gated on DRC, with the
same guarded CPL-rotation correction and OneDrive-Desktop-aware output as the EasyEDA
`mfgexport.py`.

    python mfgexport_k.py --board <b>                        # DRC gate, export, archive
    python mfgexport_k.py --board <b> --rot "U1:0=270"       # guarded rotation fix (RAW=NEW)
    python mfgexport_k.py --board <b> --skip bom,cpl --force # gerbers only, even with DRC errors

Outputs (default: the real on-screen Desktop -- ~/OneDrive/Desktop on OneDrive-KFM machines --
and always an archive under <repo>/outputs/<name>/export-YYYY-MM-DD-HHMMSS/, the deliverables
ledger of AGENTS.md):
  <name>-gerber.zip   every copper layer + paste/mask/silk both sides + Edge.Cuts, Protel
                      extensions, soldermask subtracted from silk, plus Excellon PTH/NPTH drills
  <name>-bom.csv      JLCPCB assembly format: Comment, Designator, Footprint, LCSC Part #
                      (grouped by value+footprint+LCSC; DNP excluded); rows with no LCSC code are
                      listed as a warning, never invented
  <name>-cpl.csv      JLCPCB format: Designator, Mid X, Mid Y, Layer, Rotation (mm, both sides,
                      DNP excluded), converted from `kicad-cli pcb export pos --format csv`
  manifest.json       what was written, KiCad version, DRC counts, rotation edits

THE ROTATION GUARD. A footprint's CPL rotation is only as good as its library's zero
orientation against JLCPCB's expectation, and that is settled by a test order (plan E7), not by
reasoning. `--rot DES:RAW=NEW` rewrites one part's rotation ONLY if the exported raw value is
RAW (a part that moved needs its offset re-derived); `--rot DES:+90` applies a delta. Nothing
else is touched. Until E7 has run, every rotation in the CPL is UNVERIFIED and the manifest
says so.

The DRC gate refuses to export a board with errors (unconnected items included) unless
`--force`; warnings are listed, never blocking.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
from kicadcli import KicadCli  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
NON_COPPER = ["F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask", "Edge.Cuts"]
LCSC_FIELDS = ("LCSC Part #", "LCSC", "JLCPCB Part #", "JLC Part")


def resolve_desktop() -> Path:
    home = Path.home()
    for cand in (home / "OneDrive" / "Desktop", home / "Desktop"):
        if cand.is_dir():
            return cand
    return home


def parse_rot(s: str) -> dict[str, tuple]:
    out = {}
    for item in (x.strip() for x in s.split(",") if x.strip()):
        des, spec = item.split(":", 1)
        if "=" in spec:
            raw, new = spec.split("=")
            out[des] = ("set", int(float(raw)), int(float(new)))
        else:
            out[des] = ("delta", int(float(spec)))
    return out


def copper_layers(pcb: kd.Pcb) -> list[str]:
    from dsngen_k import copper_layers as _cl
    return _cl(pcb)


def export_gerbers(k: KicadCli, pcb_p: Path, work: Path, layers: list[str]) -> list[Path]:
    gdir = work / "gerber"
    gdir.mkdir(parents=True, exist_ok=True)
    k.run(["pcb", "export", "gerbers", "-o", str(gdir) + os.sep, "--layers", ",".join(layers + NON_COPPER),
           "--subtract-soldermask", "--no-x2", str(pcb_p)])
    k.run(["pcb", "export", "drill", "-o", str(gdir) + os.sep, "--format", "excellon", "--excellon-units", "mm",
           "--excellon-separate-th", "--generate-map", "--map-format", "gerberx2", str(pcb_p)])
    return sorted(p for p in gdir.iterdir() if p.is_file())


def export_bom(k: KicadCli, sch_p: Path, out: Path) -> tuple[list[dict], list[str]]:
    lcsc = None
    sch_text = sch_p.read_text(encoding="utf-8", errors="replace")
    for f in LCSC_FIELDS:
        if f'(property "{f}"' in sch_text:
            lcsc = f
            break
    lcsc = lcsc or LCSC_FIELDS[0]
    tmp = out.with_suffix(".raw.csv")
    k.run(["sch", "export", "bom", "-o", str(tmp), "--fields", f"Value,Reference,Footprint,{lcsc}",
           "--labels", f"Comment,Designator,Footprint,LCSC Part #", "--group-by", f"Value,Footprint,{lcsc}",
           "--exclude-dnp", "--ref-range-delimiter", "", str(sch_p)])
    rows = list(csv.DictReader(io.StringIO(tmp.read_text(encoding="utf-8-sig"))))
    tmp.unlink(missing_ok=True)
    missing = [r["Designator"] for r in rows if not (r.get("LCSC Part #") or "").strip()]
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
        for r in rows:
            fp = (r.get("Footprint") or "").split(":")[-1]
            w.writerow([r.get("Comment", ""), r.get("Designator", ""), fp, r.get("LCSC Part #", "")])
    return rows, missing


def export_cpl(k: KicadCli, pcb_p: Path, out: Path, rot: dict[str, tuple]) -> tuple[int, list[str], list[str]]:
    tmp = out.with_suffix(".raw.csv")
    k.run(["pcb", "export", "pos", "-o", str(tmp), "--format", "csv", "--units", "mm", "--side", "both",
           "--exclude-dnp", str(pcb_p)])
    rows = list(csv.DictReader(io.StringIO(tmp.read_text(encoding="utf-8-sig"))))
    tmp.unlink(missing_ok=True)
    changed, warn = [], []
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        for r in rows:
            des = r.get("Ref") or r.get("Designator") or ""
            cur = int(round(float(r.get("Rot") or r.get("Rotation") or 0))) % 360
            new = cur
            if des in rot:
                spec = rot[des]
                if spec[0] == "set":
                    if cur != spec[1] % 360:
                        sys.exit(f"ROTATION GUARD: {des} exports {cur}, expected raw {spec[1]} (a part moved; re-derive --rot)")
                    new = spec[2] % 360
                else:
                    new = (cur + spec[1]) % 360
                changed.append(f"{des} {cur}->{new}")
            side = (r.get("Side") or r.get("Layer") or "top").lower()
            w.writerow([des, f"{float(r.get('PosX', 0)):.4f}mm", f"{float(r.get('PosY', 0)):.4f}mm",
                        "Bottom" if side.startswith("b") else "Top", new])
    missing = [d for d in rot if d not in {r.get("Ref") or r.get("Designator") for r in rows}]
    if missing:
        warn.append(f"--rot designators not in CPL: {missing}")
    return len(rows), changed, warn


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--name", help="file prefix (default: board)")
    ap.add_argument("--rot", default="")
    ap.add_argument("--out", help="output directory (default: the on-screen Desktop)")
    ap.add_argument("--skip", default="", help="comma list of gerber,bom,cpl")
    ap.add_argument("--no-archive", action="store_true")
    ap.add_argument("--force", action="store_true", help="export despite DRC errors")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    pcb_p, sch_p = bd / f"{a.board}.kicad_pcb", bd / f"{a.board}.kicad_sch"
    name = a.name or a.board
    skip = {s for s in a.skip.split(",") if s}
    rot = parse_rot(a.rot)
    k = KicadCli()
    pcb = kd.Pcb(pcb_p)

    # ---- DRC gate: zones must be filled (Gerbers do not fill), then errors block
    unfilled = [z for z in pcb.zones() if kd.first(z, "filled_polygon") is None]
    if unfilled:
        print(f"{len(unfilled)} zone(s) have no fill -- refilling headlessly first")
        k.refill_zones(pcb_p)
    rep = k.drc(pcb_p, schematic_parity=sch_p.exists())
    errors = rep.count("error") + len(rep.unconnected) + len(rep.parity)
    print(f"DRC: {rep.count('error')} error(s), {len(rep.unconnected)} unconnected, {len(rep.parity)} parity, {rep.count('warning')} warning(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    if errors and not a.force:
        sys.exit("refusing to export a board with DRC errors (use --force to override)")

    work = Path(a.out) if a.out else resolve_desktop()
    work.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    tmpdir = ROOT / ".tmp" / f"mfg-{a.board}-{stamp}"
    tmpdir.mkdir(parents=True, exist_ok=True)
    manifest = {"board": a.board, "name": name, "kicad": rep.kicad_version, "time": stamp,
                "drc": {"errors": rep.count("error"), "unconnected": len(rep.unconnected), "warnings": rep.count("warning")},
                "files": [], "rotation_edits": [], "warnings": [],
                "rotation_status": "UNVERIFIED until a JLCPCB test order (plan E7) confirms KiCad->JLC zero orientation per footprint"}
    wrote = []
    if "gerber" not in skip:
        files = export_gerbers(k, pcb_p, tmpdir, copper_layers(pcb))
        zpath = work / f"{name}-gerber.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f, f.name)
        wrote.append(zpath)
        print(f"gerber: {len(files)} file(s) -> {zpath.name}")
    if "bom" not in skip:
        if not sch_p.exists():
            print("no schematic -- BOM skipped")
        else:
            bpath = work / f"{name}-bom.csv"
            rows, missing = export_bom(k, sch_p, bpath)
            wrote.append(bpath)
            print(f"bom: {len(rows)} line(s) -> {bpath.name}" + (f"; NO LCSC CODE: {missing}" if missing else ""))
            if missing:
                manifest["warnings"].append(f"BOM rows without LCSC code: {missing}")
    if "cpl" not in skip:
        cpath = work / f"{name}-cpl.csv"
        n, changed, warn = export_cpl(k, pcb_p, cpath, rot)
        wrote.append(cpath)
        manifest["rotation_edits"] = changed
        manifest["warnings"] += warn
        print(f"cpl: {n} part(s) -> {cpath.name}" + (f"; rotations edited: {changed}" if changed else ""))
        for w in warn:
            print("  WARNING:", w)
    manifest["files"] = [p.name for p in wrote]
    (work / f"{name}-manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    wrote.append(work / f"{name}-manifest.json")
    if wrote and not a.no_archive:
        arc = ROOT / "outputs" / name / f"export-{stamp}"
        arc.mkdir(parents=True, exist_ok=True)
        for p in wrote:
            shutil.copy(p, arc / p.name)
        print(f"archived to {arc.relative_to(ROOT)}")
    shutil.rmtree(tmpdir, ignore_errors=True)
    print("Reminder: CPL rotations are unverified until the E7 test order; rotation-sensitive parts need eyes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
