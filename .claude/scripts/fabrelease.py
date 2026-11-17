"""Fabrication RELEASE bookkeeping: what is in a package, what changed, which one to order.

A release folder (`hardware/fab/<board>/export-YYYY-MM-DD-HHMMSS/` or `.../export-<date>-A4.1/`)
holds exactly the three upload files (Gerber zip, BOM, CPL) plus a README. Once a package has
been reviewed or sent anywhere it is IMMUTABLE: a fix is a NEW folder whose README states what
changed against its predecessor, and the old README gets a one-line SUPERSEDED banner and is
otherwise left as released (the reviewer of stratos2-comms-v2 asked for exactly this, and it is
what lets anyone answer "which files did we order?" months later). Full contract:
knowledge/fab-release-and-order.md.

  manifest DIR             SHA-256 + what-it-is table for the README (BOM lines/placements,
                           CPL rows, zip entries, via count)
  compare OLD NEW          per file: byte-identical / N bytes differ (with CSV cell diffs) /
                           Gerber geometric diff with copper XOR (gbrdiff)
  check DIR [--forbid T]   pre-order checks on the files themselves: BOM<->CPL designators,
                           every BOM line has an LCSC code, CPL Device vs BOM part (the
                           library-device-name trap), and any --forbid text absent from the CPL
                           (e.g. --forbid B39871B4316P810 after a CPL correction)
  supersede OLD NEW --reason "..."   insert the SUPERSEDED banner under OLD/README.md's title

usage:
  python fabrelease.py manifest hardware/fab/stratos2-comms-v2/export-2026-10-06-A4.1
  python fabrelease.py compare  <A4 dir> <A4.1 dir>
  python fabrelease.py check    <A4.1 dir> --forbid B39871B4316P810
  python fabrelease.py supersede <A4 dir> <A4.1 dir> --reason "A4.1 corrects U12's CPL Device cell"

Exit codes: check -> number of failing checks; compare -> 0 identical, 1 different.
"""
import argparse, csv, hashlib, io, os, pathlib, re, sys, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _files(d):
    d = pathlib.Path(d)
    z = sorted(d.glob("*.zip")); b = sorted(d.glob("*bom*.csv")); c = sorted(d.glob("*cpl*.csv"))
    if len(z) != 1 or len(b) != 1 or len(c) != 1:
        sys.exit(f"{d}: expected exactly one *.zip, *bom*.csv and *cpl*.csv; found "
                 f"{[p.name for p in z]}, {[p.name for p in b]}, {[p.name for p in c]}")
    return z[0], b[0], c[0]


def _sha(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


def _rows(p):
    t = pathlib.Path(p).read_bytes()
    s = t.decode("utf-16") if t[:2] in (b"\xff\xfe", b"\xfe\xff") else t.decode("utf-8-sig")
    first = s.splitlines()[0] if s else ""
    return list(csv.reader(io.StringIO(s), delimiter="\t" if "\t" in first else ","))


def _col(head, *names):
    for n in names:
        for i, h in enumerate(head):
            if h.strip().strip('"') == n:
                return i
    return None


def bom_info(p):
    r = _rows(p); h = r[0]
    di = _col(h, "Designator"); li = _col(h, "Supplier Part", "LCSC", "LCSC Part #")
    mi = _col(h, "Manufacturer Part")
    des, mpn, nolcsc = [], {}, []
    for row in r[1:]:
        if di is None or di >= len(row): continue
        ds = [d.strip() for d in row[di].split(",") if d.strip()]
        des += ds
        if li is not None and (li >= len(row) or not row[li].strip()): nolcsc.append(row[di])
        if mi is not None and mi < len(row):
            for d in ds: mpn[d] = row[mi].strip()
    return {"lines": len(r) - 1, "des": des, "mpn": mpn, "nolcsc": nolcsc}


def cpl_info(p):
    r = _rows(p); h = [x.strip('"') for x in r[0]]
    di = _col(h, "Designator"); dv = _col(h, "Device")
    rows = [x for x in r[1:] if di is not None and di < len(x) and x[di].strip()]
    return {"rows": rows, "head": h, "des": [x[di].strip('"') for x in rows],
            "dev": {x[di].strip('"'): x[dv].strip('"') for x in rows} if dv is not None else {}}


def zip_info(p):
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        vias = 0
        for f in names:
            if f.upper().endswith(".DRL") and "VIA" in f.upper():
                vias = sum(1 for l in z.read(f).decode("utf-8", "replace").splitlines()
                           if re.match(r"X-?[\d.]+Y-?[\d.]+", l.strip()))
    return {"entries": len(names), "vias": vias}


def cmd_manifest(a):
    z, b, c = _files(a.dir)
    zi, bi, ci = zip_info(z), bom_info(b), cpl_info(c)
    print("| file | SHA-256 | what |\n|---|---|---|")
    print(f"| `{z.name}` | `{_sha(z)}` | Gerber + Excellon, {zi['entries']} entries"
          f"{', %d vias' % zi['vias'] if zi['vias'] else ''} |")
    print(f"| `{b.name}` | `{_sha(b)}` | {bi['lines']} lines / {len(bi['des'])} placements |")
    print(f"| `{c.name}` | `{_sha(c)}` | {len(ci['rows'])} placements |")
    return 0


def _norm(s):
    return re.sub(r"_C\d+$", "", (s or "").strip()).upper()


def cmd_check(a):
    z, b, c = _files(a.dir)
    bi, ci = bom_info(b), cpl_info(c)
    fails = 0
    def res(ok, label, detail=""):
        nonlocal fails
        fails += 0 if ok else 1
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}{(': ' + detail) if detail else ''}")
    print(f"check {pathlib.Path(a.dir).name}")
    sb, sc = set(bi["des"]), set(ci["des"])
    res(sb == sc, "BOM and CPL name the same designators",
        f"BOM-only {sorted(sb - sc)} CPL-only {sorted(sc - sb)}" if sb != sc else f"{len(sb)} placements")
    res(len(bi["des"]) == len(sb), "no duplicate designators in the BOM")
    res(not bi["nolcsc"], "every BOM line has a supplier (LCSC) part", ", ".join(bi["nolcsc"]))
    bad = [(d, v, bi["mpn"][d]) for d, v in ci["dev"].items()
           if bi["mpn"].get(d) and _norm(v) != _norm(bi["mpn"][d])]
    res(not bad, "CPL Device matches the BOM Manufacturer Part",
        "; ".join(f"{d} Device {v} vs BOM {m} (mfgexport --cpl-device {d}:{v}={m})" for d, v, m in bad))
    text = pathlib.Path(c).read_bytes().decode("utf-8", "replace")
    for t in a.forbid or []:
        res(t not in text, f"CPL does not contain {t!r}")
    with zipfile.ZipFile(z) as zz:
        bad_members = zz.testzip()
    res(bad_members is None, "Gerber zip CRC intact", str(bad_members or ""))
    print(f"{fails} failing check(s)")
    return fails


def _csv_cell_diff(pa, pb, show=12):
    ra, rb = _rows(pa), _rows(pb)
    out = []
    for i in range(max(len(ra), len(rb))):
        x = ra[i] if i < len(ra) else None; y = rb[i] if i < len(rb) else None
        if x == y: continue
        if x is None or y is None:
            out.append(f"row {i}: {'added' if x is None else 'removed'} {(y or x)[:3]}"); continue
        for j in range(max(len(x), len(y))):
            u = x[j] if j < len(x) else ""; v = y[j] if j < len(y) else ""
            if u != v:
                col = ra[0][j].strip('"') if j < len(ra[0]) else j
                out.append(f"row {i} ({x[0].strip(chr(34))}) {col}: {u!r} -> {v!r}")
    return out[:show], len(out)


def cmd_compare(a):
    import gbrdiff
    zo, bo, co = _files(a.old); zn, bn, cn = _files(a.new)
    same = True
    print(f"compare {pathlib.Path(a.old).name} -> {pathlib.Path(a.new).name}")
    for kind, po, pn in (("BOM", bo, bn), ("CPL", co, cn)):
        A, B = po.read_bytes(), pn.read_bytes()
        if A == B:
            print(f"  {kind}: byte-identical ({_sha(pn)[:16]})"); continue
        same = False
        nbytes = sum(1 for i in range(min(len(A), len(B))) if A[i] != B[i]) + abs(len(A) - len(B))
        cells, n = _csv_cell_diff(po, pn)
        print(f"  {kind}: {nbytes} byte(s) differ, {n} cell change(s)  {_sha(po)[:16]} -> {_sha(pn)[:16]}")
        for c in cells: print("     ", c)
    if zo.read_bytes() == zn.read_bytes():
        print(f"  Gerber zip: byte-identical ({_sha(zn)[:16]})")
    else:
        print(f"  Gerber zip: bytes differ ({_sha(zo)[:16]} -> {_sha(zn)[:16]}); geometric diff:")
        g = gbrdiff.compare(str(zo), str(zn), show=3, out=lambda s: print("     ", s))
        print("  Gerber geometry:", "SAME BOARD" if g else "CHANGED")
        same = same and g
    print("VERDICT:", "identical packages" if same else "packages differ (rows above)")
    return 0 if same else 1


def cmd_supersede(a):
    old = pathlib.Path(a.old) / "README.md"
    if not old.exists(): sys.exit(f"{old} not found")
    s = old.read_text(encoding="utf-8")
    if "SUPERSEDED" in s.split("\n\n", 2)[0] + s[:600]:
        sys.exit(f"{old} already carries a SUPERSEDED banner; nothing written")
    newname = pathlib.Path(a.new).resolve().name
    banner = (f"> **SUPERSEDED by [`../{newname}/`](../{newname}/README.md).** Do not order from this "
              f"folder. {a.reason.strip()} This file is otherwise left as released.\n")
    lines = s.split("\n")
    i = next((k for k, l in enumerate(lines) if l.startswith("# ")), -1)
    lines.insert(i + 1, "\n" + banner.rstrip("\n"))
    old.write_text("\n".join(lines), encoding="utf-8", newline="")
    print(f"banner written under the title of {old}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("manifest"); p.add_argument("dir")
    p = sp.add_parser("check"); p.add_argument("dir"); p.add_argument("--forbid", action="append")
    p = sp.add_parser("compare"); p.add_argument("old"); p.add_argument("new")
    p = sp.add_parser("supersede"); p.add_argument("old"); p.add_argument("new"); p.add_argument("--reason", required=True)
    a = ap.parse_args()
    sys.exit({"manifest": cmd_manifest, "check": cmd_check, "compare": cmd_compare,
              "supersede": cmd_supersede}[a.cmd](a))


if __name__ == "__main__":
    main()
