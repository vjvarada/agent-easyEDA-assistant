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
  * The CPL "Device" column is the name of the LIBRARY DEVICE the part was drawn
    from, not the part bought. A project-local device reused for a sibling part
    (U12 on stratos2-comms-v2: device "B39871B4316P810", part B4377 / C5446802)
    exports the wrong name while BOM, Comment and LCSC code are right. Every run
    compares Device against the BOM's Manufacturer Part and prints mismatches;
    `--cpl-device DES:OLD=NEW` corrects the cell, GUARDED like `--rot RAW=NEW`
    (aborts if the exported name is not OLD). JLC identifies parts by the BOM
    LCSC code and places from Designator/Mid X/Mid Y/Layer/Rotation, so this is
    a record correction -- but reviewers read the CPL, and renaming the library
    device instead can re-sync a hand-edited footprint.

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
  --cpl-device MAP  comma list of DES:OLD=NEW for the CPL Device cell (guarded)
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
import csv
import io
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


def parse_cpl_device(s):
    out = {}
    for tok in (s or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        des, spec = tok.split(":", 1)
        if "=" not in spec:
            sys.exit("--cpl-device needs DES:OLD=NEW (guarded), got %r" % tok)
        old, new = spec.split("=", 1)
        out[des.strip()] = (old.strip(), new.strip())
    return out


def _norm_part(s):
    """EasyEDA system-library device names carry an `_C<lcsc>` suffix
    ("AO3400A_C20917"); compare without it, case-insensitively."""
    import re
    return re.sub(r"_C\d+$", "", (s or "").strip().strip('"')).upper()


def bom_parts(bom_text):
    """{designator: Manufacturer Part} from the BOM CSV ({} if no such column)."""
    text = bom_text or ""
    for sep in ("	", ","):
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=sep))
        except csv.Error:
            continue
        if not rows:
            continue
        head = [h.strip() for h in rows[0]]
        if "Designator" not in head or "Manufacturer Part" not in head:
            continue
        di, mi = head.index("Designator"), head.index("Manufacturer Part")
        out = {}
        for r in rows[1:]:
            if max(di, mi) < len(r):
                for d in r[di].split(","):
                    if d.strip():
                        out[d.strip()] = r[mi].strip()
        return out
    return {}


def device_mismatches(rows, bom_mpn):
    """CPL rows whose Device is not the BOM part: [(des, device, bom_part)]."""
    head = [h.strip('"') for h in rows[0]]
    if "Device" not in head or not bom_mpn:
        return []
    D, DES = head.index("Device"), head.index("Designator")
    bad = []
    for r in rows[1:]:
        des = r[DES].strip('"')
        dev, part = r[D].strip('"'), bom_mpn.get(des, "")
        if part and _norm_part(dev) != _norm_part(part):
            bad.append((des, dev, part))
    return bad


def bom_designators(bom_text):
    """Every designator named in the BOM CSV.

    The BOM's Designator cell holds a COMMA-SEPARATED LIST ("C1,C2,C3") because
    the BOM groups identical parts onto one line, while the CPL is one row per
    placement.  Splitting the file on commas without first locating the column
    therefore shreds the grouping -- so find the Designator column by header,
    then split the cell.

    Returns an empty set if the header cannot be found, and the caller then
    skips reconciliation rather than dropping every placement.
    """
    text = bom_text or ""
    if not text.strip():
        return set()
    # Must be a real CSV parse, not a str.split: the grouped cell is itself
    # comma-separated and quoted ("C1,C2,C3"), so splitting the LINE on commas
    # cuts the cell in half and silently returns only its first designator.
    # (Verified: the naive version returned {C1, R1} for a 4-designator BOM,
    # which would then have dropped C2 and C3 from the CPL as "not in the BOM".)
    for sep in ("\t", ","):
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=sep))
        except csv.Error:
            continue
        if not rows:
            continue
        head = [h.strip() for h in rows[0]]
        col = next((i for i, h in enumerate(head)
                    if h.lower() == "designator"), None)
        if col is None:
            continue
        out = set()
        for r in rows[1:]:
            if col >= len(r):
                continue
            for d in r[col].split(","):
                d = d.strip()
                if d:
                    out.add(d)
        if out:
            return out
    return set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="board")
    ap.add_argument("--rot", default="")
    ap.add_argument("--cpl-device", default="",
                    help="DES:OLD=NEW,... correct the CPL Device cell (guarded)")
    ap.add_argument("--pcb", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--no-archive", action="store_true")
    ap.add_argument("--keep-dnp", action="store_true",
                    help="keep CPL rows for parts absent from the BOM "
                         "(JLCPCB will warn that they are not in the BOM)")
    a = ap.parse_args()
    rot = parse_rot(a.rot)
    cpldev = parse_cpl_device(a.cpl_device)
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

        bom_des = bom_designators(res.get("bom") or "")

        if "cpl" not in skip and res.get("cpl"):
            rows = [ln.split("\t") for ln in res["cpl"].splitlines() if ln.strip()]
            head = [h.strip('"') for h in rows[0]]
            idx = {h: i for i, h in enumerate(head)}
            ROT, DES = idx["Rotation"], idx["Designator"]

            # ---- reconcile the CPL against the BOM -------------------------
            # A DNP part (addIntoBom=false) is PLACED on the board, so it
            # appears in the CPL, but it is deliberately absent from the BOM.
            # JLCPCB compares the two and rejects the pair with
            #   "<designators> don't exist in the BOM file"
            # Dropping those rows is the correct fix -- they are intentionally
            # not fitted -- but it MUST be announced. Silently deleting
            # placements is how a part that should have been assembled goes
            # missing, and the CPL is the file nobody re-reads.
            if bom_des and not a.keep_dnp:
                keep, dropped = [rows[0]], []
                for r in rows[1:]:
                    d = r[DES].strip('"')
                    if d in bom_des:
                        keep.append(r)
                    else:
                        dropped.append(d)
                if dropped:
                    print("CPL: dropped %d placement(s) absent from the BOM "
                          "(deliberately not fitted): %s"
                          % (len(dropped), ", ".join(sorted(dropped))))
                    print("     --keep-dnp keeps them; JLCPCB will then warn "
                          "that they are not in the BOM.")
                rows = keep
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
            # ---- CPL Device cell: guarded correction, then the always-on check
            devchanged = []
            if cpldev:
                if "Device" not in idx:
                    sys.exit("ABORT: --cpl-device given but the CPL has no Device column")
                DEV = idx["Device"]
                for r in rows[1:]:
                    des = r[DES].strip('"')
                    if des not in cpldev:
                        continue
                    old, new = cpldev[des]
                    cur = r[DEV].strip('"')
                    if cur != old:
                        sys.exit("ABORT: %s CPL Device %r != expected %r "
                                 "(the library device changed; re-check --cpl-device)"
                                 % (des, cur, old))
                    r[DEV] = '"%s"' % new
                    devchanged.append("%s %s->%s" % (des, old, new))
                missing = [d for d in cpldev if d not in
                           {r[DES].strip('"') for r in rows[1:]}]
                if missing:
                    sys.exit("ABORT: --cpl-device designators not in CPL: %s" % missing)
            print("CPL Device corrected:", ", ".join(devchanged) or "(none)")
            bad = device_mismatches(rows, bom_parts(res.get("bom") or ""))
            if bad:
                print("  WARNING: CPL Device differs from the BOM Manufacturer Part "
                      "(the drawing device's name, not the part bought):")
                for des, dev, part in bad:
                    print("    %-6s Device %-24s BOM %s" % (des, dev, part))
                print("  If the BOM part is right, re-export with --cpl-device \"%s\""
                      % ",".join("%s:%s=%s" % b for b in bad))
            tag = "_corrected" if (changed or devchanged) else ""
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
