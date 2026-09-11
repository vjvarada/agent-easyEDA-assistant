#!/usr/bin/env python3
"""kicadlib.py -- LCSC parts -> per-board KiCad libraries + symbol metrics (the KiCad fork's
`lib_Device.getByLcscIds` and `schlayout --measure`).

    python kicadlib.py fetch   --board <b> C7593 C21190 ...   # or --from-plan
    python kicadlib.py metrics --board <b> [codes...]          # symbol-metrics.json for schlayout
    python kicadlib.py tables  --board <b>                     # sym-lib-table / fp-lib-table
    python kicadlib.py status  --board <b>

fetch  runs JLC2KiCadLib 1.3.1 (MIT; the converter whose pad geometry matched the EasyEDA
       measurement to <= 0.002 mm on 8/8 stratos2 parts, E5) into `boards/<b>/lib/`:
         lib/jlc.kicad_sym            one symbol per LCSC code (Value = MPN, LCSC property)
         lib/jlc.pretty/<FP>.kicad_mod
         lib/3d/<FP>.step             referenced as ${KIPRJMOD}/lib/3d/<FP>.step
         lib/manifest.json            {lcsc: {symbol, footprint, value, model, fetched}}
       then normalises `$(KIPRJMOD)` -> `${KIPRJMOD}` (JLC2KiCadLib writes the legacy
       parenthesis form) and adds the JLCPCB BOM field `LCSC Part #` to every symbol.
       Raw EasyEDA JSON is NOT cached by the converter; `fpvalidate.py` re-fetches it.
metrics writes $AGENT_CACHE_DIR/symbol-metrics.json entries in schlayout's schema, computed
       from the .kicad_sym pins/graphics -- no live app, no staging sheet:
         units: 1 = 10 mil = 0.254 mm (EasyEDA schematic units the solver is written in)
         frame: sheet y-DOWN (library y-up is flipped)
         pins:     {num: [x, y]}      pin CONNECTION point
         pindirs:  {num: deg}         OUTWARD exit direction, 0=+x 90=+y(down) 180=-x 270=-y(up)
                                      = (180 - kicad_pin_angle) % 360  (KiCad angles point INTO the body, y-up)
         bbox:     body graphics only (schlayout unions the pins itself)
         pinnames: {num: name}
         lib_id:   "jlc:NAME"         so schgen-k can place it
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
from kicaddoc import Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
UNIT_MM = 0.254
CACHE_DIR = Path(os.environ.get("AGENT_CACHE_DIR") or (Path(__file__).resolve().parent / "cache-kicad"))
LIB_NICK = "jlc"


def board_dir(board: str) -> Path:
    return ROOT / "boards" / board


def lib_dir(board: str) -> Path:
    return board_dir(board) / "lib"


def manifest_path(board: str) -> Path:
    return lib_dir(board) / "manifest.json"


def load_manifest(board: str) -> dict:
    p = manifest_path(board)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# --------------------------------------------------------------------------- fetch


def fetch(board: str, codes: list[str], force: bool = False) -> dict:
    man = load_manifest(board)
    todo = [c for c in dict.fromkeys(codes) if (force or c not in man) and not c.startswith("SYS:")]
    ld = lib_dir(board)
    ld.mkdir(parents=True, exist_ok=True)
    if todo:
        exe = shutil.which("JLC2KiCadLib")
        if not exe:
            raise SystemExit("JLC2KiCadLib not on PATH: pip install JLC2KiCadLib==1.3.1")
        cmd = [exe, *todo, "-dir", str(ld), "-symbol_lib", LIB_NICK, "-symbol_lib_dir", ".",
               "-footprint_lib", LIB_NICK, "-models", "STEP", "-model_dir", "3d",
               "-model_base_variable", "KIPRJMOD", "-logging_level", "WARNING"]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            print(p.stdout[-2000:], p.stderr[-2000:])
            raise SystemExit(f"JLC2KiCadLib failed ({p.returncode})")
        if p.stderr.strip():
            print(p.stderr.strip()[-1500:])
    _normalise(board)
    sym = kd.SymLib(ld / f"{LIB_NICK}.kicad_sym")
    for s in kd.all_(sym.root, "symbol"):
        lcsc = kd.prop(s, "LCSC")
        if not lcsc:
            continue
        fp = kd.prop(s, "Footprint") or ""
        model = None
        if fp:
            fpn = fp.split(":")[-1]
            mp = ld / f"{LIB_NICK}.pretty" / f"{fpn}.kicad_mod"
            if mp.exists():
                models = kd.Footprint(mp).models()
                model = models[0] if models else None
        man[lcsc] = {"symbol": f"{LIB_NICK}:{s[1]}", "footprint": fp, "value": kd.prop(s, "Value") or s[1],
                     "datasheet": kd.prop(s, "Datasheet") or "", "model": model,
                     "model_exists": bool(model and (ld / Path(model.replace("${KIPRJMOD}/lib/", ""))).exists()),
                     "fetched": time.strftime("%Y-%m-%d")}
    missing = [c for c in codes if c not in man]
    manifest_path(board).write_text(json.dumps(man, indent=1, sort_keys=True), encoding="utf-8")
    write_tables(board)
    print(f"fetch: {len(todo)} converted, {len(man)} in manifest, {len(missing)} missing {missing or ''}")
    return man


def _normalise(board: str) -> None:
    """Move JLC2KiCadLib's `lib/jlc/*.kicad_mod` + `lib/jlc/3d/` into the KiCad layout
    `lib/jlc.pretty/` + `lib/3d/`; `$(KIPRJMOD)/3d/X.step` -> `${KIPRJMOD}/lib/3d/X.step`;
    add `LCSC Part #`."""
    ld = lib_dir(board)
    pretty = ld / f"{LIB_NICK}.pretty"
    raw = ld / LIB_NICK
    if raw.is_dir():
        pretty.mkdir(exist_ok=True)
        (ld / "3d").mkdir(exist_ok=True)
        for mp in raw.glob("*.kicad_mod"):
            shutil.move(str(mp), str(pretty / mp.name))
        for st in (raw / "3d").glob("*") if (raw / "3d").is_dir() else []:
            shutil.move(str(st), str(ld / "3d" / st.name))
        shutil.rmtree(raw, ignore_errors=True)
    # JLC2KiCadLib writes LEGACY KiCad-5 footprints (`(module ...)`, `(fp_arc ... (angle))`,
    # `(width)`): KiCad's footprint loader accepts them, but a raw embed into a 20260206
    # board fails with "Expecting 'mid'". Upgrade the library in place with KiCad's own
    # converter first, so what we embed is what KiCad 10 writes.
    from kicadcli import KicadCli
    k = KicadCli()
    if pretty.is_dir():
        k.run(["fp", "upgrade", "--force", str(pretty)])
    if (ld / f"{LIB_NICK}.kicad_sym").exists():
        k.run(["sym", "upgrade", "--force", str(ld / f"{LIB_NICK}.kicad_sym")])
    for mp in pretty.glob("*.kicad_mod"):
        fp = kd.Footprint(mp)
        changed = False
        for m in kd.all_(fp.root, "model"):
            new = re.sub(r"^\$\((KIPRJMOD)\)/", r"${\1}/lib/", m[1])
            new = new.replace("${KIPRJMOD}/3d/", "${KIPRJMOD}/lib/3d/")
            if new != m[1]:
                m[1] = new
                changed = True
        if changed:
            fp.save()
    sp = ld / f"{LIB_NICK}.kicad_sym"
    if sp.exists():
        lib = kd.SymLib(sp)
        changed = False
        for s in kd.all_(lib.root, "symbol"):
            lcsc = kd.prop(s, "LCSC")
            if lcsc and kd.prop(s, "LCSC Part #") is None:
                kd.set_prop(s, "LCSC Part #", lcsc, hide=True)
                changed = True
            # EasyEDA pin types come across as `input` on passives (R/C/L/LED...), which makes
            # KiCad ERC fire `pin_not_driven` on every resistor. A two-pin part whose pins are
            # all `input` is a passive.
            pins = list(kd.walk(s, "pin"))
            if 1 <= len(pins) <= 2 and all(str(pn[1]) in ("input", "unspecified") for pn in pins):
                for pn in pins:
                    pn[1] = Sym("passive")
                changed = True
        if changed:
            lib.save()


def write_tables(board: str) -> None:
    bd = board_dir(board)
    (bd / "sym-lib-table").write_text(
        f'(sym_lib_table\n\t(version 7)\n\t(lib (name "{LIB_NICK}")(type "KiCad")(uri "${{KIPRJMOD}}/lib/{LIB_NICK}.kicad_sym")(options "")(descr "JLC2KiCadLib per-LCSC symbols"))\n)\n',
        encoding="utf-8")
    (bd / "fp-lib-table").write_text(
        f'(fp_lib_table\n\t(version 7)\n\t(lib (name "{LIB_NICK}")(type "KiCad")(uri "${{KIPRJMOD}}/lib/{LIB_NICK}.pretty")(options "")(descr "JLC2KiCadLib per-LCSC footprints"))\n)\n',
        encoding="utf-8")


# --------------------------------------------------------------------------- symbol metrics


def _graphic_bbox(sym: list) -> tuple[float, float, float, float] | None:
    xs, ys = [], []
    for unit in kd.all_(sym, "symbol"):
        for g in kd.children(unit):
            t = kd.tag(g)
            if t == "rectangle":
                for k in ("start", "end"):
                    a = kd.atoms(kd.first(g, k)); xs.append(float(a[0])); ys.append(float(a[1]))
            elif t in ("polyline", "bezier"):
                pp = kd.first(g, "pts")
                for xy in kd.all_(pp, "xy") if pp else []:
                    a = kd.atoms(xy); xs.append(float(a[0])); ys.append(float(a[1]))
            elif t == "circle":
                c = kd.atoms(kd.first(g, "center")); r = float(kd.first(g, "radius")[1])
                xs += [c[0] - r, c[0] + r]; ys += [c[1] - r, c[1] + r]
            elif t == "arc":
                for k in ("start", "mid", "end"):
                    a = kd.atoms(kd.first(g, k)); xs.append(float(a[0])); ys.append(float(a[1]))
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def symbol_metrics_entry(sym: list, lib_id: str) -> dict:
    pins = kd.SymLib.pins(sym)
    u = lambda v: round(v / UNIT_MM, 3)
    body = _graphic_bbox(sym)
    if body:
        x0, y0, x1, y1 = body
        bbox = [u(x0), u(-y1), u(x1), u(-y0)]  # y-up -> y-down
    else:
        xs = [u(p["x"]) for p in pins] or [0]; ys = [u(-p["y"]) for p in pins] or [0]
        bbox = [min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10]
    entry = {"name": lib_id.split(":")[-1], "lib_id": lib_id, "bbox": bbox,
             "pins": {}, "pindirs": {}, "pinnames": {}, "units_mm": UNIT_MM, "frame": "y-down"}
    for p in pins:
        n = str(p["number"])
        entry["pins"][n] = [u(p["x"]), u(-p["y"])]
        entry["pindirs"][n] = int((180 - p["rot"]) % 360)
        entry["pinnames"][n] = p["name"]
    return entry


def metrics(board: str, codes: list[str] | None = None) -> dict:
    man = load_manifest(board)
    codes = codes or list(man)
    lib = kd.SymLib(lib_dir(board) / f"{LIB_NICK}.kicad_sym")
    cache_p = CACHE_DIR / "symbol-metrics.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    n = 0
    for c in codes:
        m = man.get(c)
        if not m:
            print(f"  {c}: not in manifest (run fetch)")
            continue
        sym = lib.symbol(m["symbol"].split(":", 1)[1])
        if sym is None:
            print(f"  {c}: symbol {m['symbol']} missing from library")
            continue
        cache[c] = symbol_metrics_entry(sym, m["symbol"])
        n += 1
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_p.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    print(f"metrics: {n} symbol(s) measured from {LIB_NICK}.kicad_sym; cache now {len(cache)} -> {cache_p}")
    return cache


def codes_from_plan(board: str) -> list[str]:
    plan = json.loads((board_dir(board) / "plan.json").read_text(encoding="utf-8"))
    out = []
    for b in plan.get("blocks", []):
        for p in b.get("parts", []):
            c = p.get("lcsc")
            if c and (c.startswith("C") or c.startswith("SYS:")) and c not in out:
                out.append(c)   # SYS:<uuid>@<lib> ids (EasyEDA system/custom devices) are hand-made lib entries: measured, never fetched
    return out


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["fetch", "metrics", "tables", "status"])
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--board", required=True)
    ap.add_argument("--from-plan", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    codes = list(a.codes)
    if a.from_plan:
        codes += [c for c in codes_from_plan(a.board) if c not in codes]
    if a.cmd == "fetch":
        fetch(a.board, codes, a.force)
    elif a.cmd == "metrics":
        metrics(a.board, codes or None)
    elif a.cmd == "tables":
        write_tables(a.board)
        print("tables written")
    else:
        man = load_manifest(a.board)
        print(f"{a.board}: {len(man)} parts in {lib_dir(a.board)}")
        for c, m in sorted(man.items()):
            print(f"  {c:12} {m['symbol']:40} {m['footprint']:45} model={'ok' if m.get('model_exists') else 'MISSING'}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
