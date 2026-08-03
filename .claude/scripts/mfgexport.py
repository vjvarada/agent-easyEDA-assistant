"""One-command manufacturing export: Gerber + BOM + CPL from the live board.

Reuses the verified extraction path (learned the slow way; see
knowledge/eagle-migration.md §5 and the memories easyeda-manufacture-data-over-bridge
+ easyeda-eagle-cpl-rotation-offset):

  * CSV files come out of the File object with `await f.text()`.
  * The Gerber zip comes out as `arrayBuffer()` -> chunked `btoa` -> base64,
    decoded here. `getGerberFile()` with no args = the JLCPCB 4-layer set.
  * EAGLE-imported IC footprints export the CPL *Rotation* off by a fixed
    per-footprint delta. Correct it here with `--rot`, GUARDED: the `RAW=NEW`
    form refuses to write if the raw rotation isn't what you validated (a part
    moved -> re-derive the offset). Native footprints / passives / crystals are
    left alone.

Exports the *currently open* PCB document (open it in EasyEDA first), so it
works for any board with no docs.json. Output lands on the real on-screen
Desktop — on Windows OneDrive-KFM machines that is ~/OneDrive/Desktop, NOT
~/Desktop (which the OS still reports as "Desktop"); this resolves both.

Usage:
  python .claude/scripts/mfgexport.py --name TDToolboardV2 \
      --rot "U2:0=270,U5:0=270,U6:180=90,U7:270=180"

  --name PREFIX   basename for the bom/cpl files (default: board)
  --rot  MAP      comma list of DES:SPEC; SPEC is either `+270`/`-90` (delta,
                  mod 360) or `RAW=NEW` (guarded: assert raw==RAW, set NEW).
                  TD Toolboard V2 preset: U2:0=270,U5:0=270,U6:180=90,U7:270=180
  --pcb  UUID     force a specific PCB doc instead of the active one
  --out  DIR      output directory (default: resolved Desktop)
  --skip LIST     comma list of {gerber,bom,cpl} to skip
  --no-archive    skip the outputs/<name>/<date>/ repo archive copy

Every run is also archived to <repo>/outputs/<name>/export-YYYY-MM-DD-HHMMSS/
(the DOE deliverables ledger — see AGENTS.md); the Desktop copy stays the
user-facing upload set.
"""
import argparse
import base64
import os
import shutil
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from edabridge import active_doc, ensure_doc, exj, DOC_PCB  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def resolve_desktop():
    home = os.path.expanduser("~")
    for cand in (os.path.join(home, "OneDrive", "Desktop"),
                 os.path.join(home, "Desktop")):
        if os.path.isdir(cand):
            return cand
    return home


def parse_rot(s):
    out = {}
    for tok in (s or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        des, spec = tok.split(":", 1)
        if "=" in spec:
            raw, new = spec.split("=", 1)
            out[des.strip()] = ("exact", int(raw), int(new))
        else:
            out[des.strip()] = ("delta", int(spec))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="board")
    ap.add_argument("--rot", default="")
    ap.add_argument("--pcb", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--no-archive", action="store_true")
    a = ap.parse_args()
    rot = parse_rot(a.rot)
    skip = {s.strip() for s in a.skip.split(",") if s.strip()}
    outdir = a.out or resolve_desktop()
    os.makedirs(outdir, exist_ok=True)

    if a.pcb:
        ensure_doc(a.pcb, DOC_PCB, "PCB")
    info = active_doc() or {}
    if info.get("documentType") not in (DOC_PCB, None) and not a.pcb:
        sys.exit("active document is not a PCB (type=%s); open the PCB or pass "
                 "--pcb UUID" % info.get("documentType"))
    print("exporting PCB:", info.get("uuid"), "->", outdir)

    wrote = []

    # ---- CSV exports (BOM + CPL) in one bridge call ----
    if {"bom", "cpl"} - skip:
        res = exj("""
          const cpl = await eda.pcb_ManufactureData.getPickAndPlaceFile('cpl','csv');
          const bom = await eda.pcb_ManufactureData.getBomFile('bom','csv');
          return JSON.stringify({cpl: cpl ? await cpl.text() : '',
                                 bom: bom ? await bom.text() : ''});
        """, timeout=400)

        if "bom" not in skip and res.get("bom"):
            p = os.path.join(outdir, "%s_bom.csv" % a.name)
            open(p, "w", encoding="utf-8", newline="").write(res["bom"])
            wrote.append(p)

        if "cpl" not in skip and res.get("cpl"):
            rows = [ln.split("\t") for ln in res["cpl"].splitlines() if ln.strip()]
            head = [h.strip('"') for h in rows[0]]
            idx = {h: i for i, h in enumerate(head)}
            ROT, DES = idx["Rotation"], idx["Designator"]
            changed = []
            for r in rows[1:]:
                des = r[DES].strip('"')
                if des not in rot:
                    continue
                cur = int(r[ROT].strip('"'))
                kind = rot[des][0]
                if kind == "exact":
                    _, raw, new = rot[des]
                    if cur != raw:
                        sys.exit("ABORT: %s raw rotation %d != expected %d "
                                 "(a part moved; re-derive --rot)" % (des, cur, raw))
                    newrot = new
                else:
                    newrot = (cur + rot[des][1]) % 360
                r[ROT] = '"%d"' % newrot
                changed.append("%s %d->%d" % (des, cur, newrot))
            tag = "_corrected" if changed else ""
            p = os.path.join(outdir, "%s_cpl%s.csv" % (a.name, tag))
            open(p, "w", encoding="utf-8", newline="").write(
                "\n".join("\t".join(r) for r in rows) + "\n")
            wrote.append(p)
            print("CPL rotation corrected:", ", ".join(changed) or "(none)")
            if rot:
                missing = [d for d in rot if d not in
                           {r[DES].strip('"') for r in rows[1:]}]
                if missing:
                    print("  WARNING: --rot designators not in CPL:", missing)

    # ---- Gerber zip (chunked base64) ----
    if "gerber" not in skip:
        g = exj("""
          const f = await eda.pcb_ManufactureData.getGerberFile();
          if (!f) return JSON.stringify({ok:0});
          const b = new Uint8Array(await f.arrayBuffer());
          let s = '';
          for (let i=0;i<b.length;i+=8192) s += String.fromCharCode.apply(null, b.subarray(i, i+8192));
          return JSON.stringify({ok:1, name:String(f.name||'gerber.zip'),
                                 size:b.length, b64:btoa(s)});
        """, timeout=400)
        if g.get("ok"):
            data = base64.b64decode(g["b64"])
            assert len(data) == g["size"], "gerber size mismatch"
            p = os.path.join(outdir, g["name"])
            open(p, "wb").write(data)
            with zipfile.ZipFile(p) as z:
                n = len(z.namelist())
            wrote.append(p)
            print("gerber zip OK: %d bytes, %d entries" % (len(data), n))
        else:
            print("WARNING: getGerberFile returned nothing")

    print("\nwrote %d file(s) to %s:" % (len(wrote), outdir))
    for p in wrote:
        print("  ", os.path.basename(p))

    # ---- archive the run into the repo's deliverables ledger ----
    if wrote and not a.no_archive:
        repo = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        arc = os.path.join(repo, "outputs", a.name,
                           time.strftime("export-%Y-%m-%d-%H%M%S"))
        os.makedirs(arc, exist_ok=True)
        for p in wrote:
            shutil.copy2(p, arc)
        print("archived to", os.path.relpath(arc, repo))
    if rot:
        print("\nReminder: rotation-sensitive parts NOT in --rot (crystals, "
              "diodes) are uncorrected — verify them in the JLCPCB preview.")


if __name__ == "__main__":
    main()
