#!/usr/bin/env python3
"""schplan.py -- validate a schgen IR BEFORE anything touches the live sheet.

Pipeline stage 2 of knowledge/auto-design-philosophy.md (VALIDATE IR).
schgen.py wipes the active schematic before placing, so a malformed IR used
to cost the whole sheet; this gate runs first and costs nothing.

Checks (offline, no bridge needed):
  * structure: unique part ids, LCSC id format, numeric coords, legal
    rotations, pin->net maps present
  * connectivity: every net has >=2 pins (a 1-pin net is an open by
    construction; single-pin nets must be named NC or NC_*)
  * wires[]: even-length polylines, no zero-length segments (memory:
    eagle-import-degenerate-wires), orthogonal only, nets non-empty
  * ports[]: legal direction, net names that actually exist in the design
  * geometry: duplicate part positions, off-grid part origins (warn)
  * pin existence per part, IF the symbol-metrics cache knows the device
    (schlayout.py --measure builds the cache)

Optionally (--live) resolves every LCSC id via lib_Device.getByLcscIds to
catch typos before schgen wipes the sheet. Read-only, safe.

Usage:
    python .claude/scripts/schplan.py <ir.json> [--live]

Exit non-zero on any error. Warnings alone exit 0.
Importable: schplan.validate(ir) -> (errors, warnings);
            schplan.check_devices_live(ir) -> errors.
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

METRICS_CACHE = HERE / "cache" / "symbol-metrics.json"
GRID = 5                      # EasyEDA sch snap grid, sheet units
LEGAL_ROT = {0, 90, 180, 270}
PORT_DIRS = {"IN", "OUT", "BI"}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load_metrics() -> dict:
    if METRICS_CACHE.is_file():
        try:
            return json.loads(METRICS_CACHE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def validate(ir: dict) -> tuple[list[str], list[str]]:
    """Full offline validation. Returns (errors, warnings)."""
    errs: list[str] = []
    warns: list[str] = []

    parts = ir.get("parts")
    if not isinstance(parts, list) or not parts:
        return (["'parts' must be a non-empty list"], [])

    metrics = load_metrics()
    ids: set[str] = set()
    positions: dict[tuple, str] = {}
    net_pins: dict[str, list[str]] = {}

    for i, p in enumerate(parts):
        pid = p.get("id") or f"parts[{i}]"
        if not p.get("id"):
            errs.append(f"parts[{i}]: missing 'id'")
        elif p["id"] in ids:
            errs.append(f"{pid}: duplicate part id")
        ids.add(pid)

        lcsc = p.get("lcsc", "")
        # 'SYS:<deviceUuid>@<libraryUuid>' = system-library device with no
        # LCSC id (e.g. the Place->Test Point part) -- see schlayout/schgen
        if not (isinstance(lcsc, str)
                and ((lcsc.startswith("C") and lcsc[1:].isdigit())
                     or (lcsc.startswith("SYS:") and "@" in lcsc))):
            errs.append(f"{pid}: bad LCSC id {lcsc!r} "
                        "(want 'C<digits>' or 'SYS:<uuid>@<lib>')")

        if not (_num(p.get("x")) and _num(p.get("y"))):
            errs.append(f"{pid}: x/y must be numbers")
        else:
            # page-scoped: multi-page IRs restart each page at the sheet
            # origin, so identical coordinates on different pages are fine
            key = (p.get("page"), round(p["x"], 3), round(p["y"], 3))
            if key in positions:
                errs.append(f"{pid}: same position as {positions[key]} {key}")
            positions[key] = pid
            if p["x"] % GRID or p["y"] % GRID:
                warns.append(f"{pid}: origin {key} off the {GRID}-unit grid")

        if p.get("rot", 0) not in LEGAL_ROT:
            errs.append(f"{pid}: rotation {p.get('rot')!r} not in {sorted(LEGAL_ROT)}")

        nets = p.get("nets")
        if not isinstance(nets, dict) or not nets:
            errs.append(f"{pid}: missing 'nets' (pin -> net map)")
            continue
        known_pins = set((metrics.get(lcsc) or {}).get("pins") or [])
        for pin, net in nets.items():
            if not (isinstance(net, str) and net.strip()):
                errs.append(f"{pid}.{pin}: empty net name")
                continue
            net_pins.setdefault(net, []).append(f"{pid}.{pin}")
            if known_pins and str(pin) not in known_pins:
                errs.append(f"{pid}.{pin}: pin not on device {lcsc} "
                            f"(cache says {sorted(known_pins)})")
        # A TWO-PIN part with an unconnected pin is never intentional -- it is
        # a component in series with nothing. Caught on the N600: D1, the
        # Zener that GENERATES the 10 V PWM rail by clamping, had its anode
        # missing from GND, so PWM_IO would have sat at full VBB (16 V) and
        # driven that straight out of the control connector. The spec drew it
        # correctly; the netlist lost it in transcription, and every gate
        # passed because each net still had >=2 pins.
        # Multi-pin devices are exempt: unused/NC pins are normal there.
        if known_pins and len(known_pins) == 2:
            floating = sorted(known_pins - {str(k) for k in nets})
            if floating:
                errs.append(
                    f"{pid}: 2-pin device with pin {','.join(floating)} on no "
                    f"net -- in series with nothing. Connect it, or drop the "
                    f"part.")

    for net, pins in sorted(net_pins.items()):
        if len(pins) < 2 and not net.upper().startswith("NC"):
            errs.append(f"net {net!r} has only 1 pin ({pins[0]}) -- an open "
                        f"by construction; name it NC_* if intentional")

    for i, w in enumerate(ir.get("wires") or []):
        line = w.get("line")
        tag = f"wires[{i}] ({w.get('net', '?')})"
        if not (isinstance(line, list) and len(line) >= 4 and len(line) % 2 == 0
                and all(_num(v) for v in line)):
            errs.append(f"{tag}: 'line' must be an even list of >=4 numbers")
            continue
        pts = list(zip(line[::2], line[1::2]))
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if x1 == x2 and y1 == y2:
                errs.append(f"{tag}: zero-length segment at ({x1},{y1})")
            elif x1 != x2 and y1 != y2:
                errs.append(f"{tag}: diagonal segment "
                            f"({x1},{y1})->({x2},{y2}); orthogonal only")
        if not (isinstance(w.get("net"), str) and w["net"].strip()):
            errs.append(f"wires[{i}]: empty net name")
        elif w["net"] not in net_pins:
            warns.append(f"{tag}: net not used by any pin")

    for i, p in enumerate(ir.get("ports") or []):
        tag = f"ports[{i}] ({p.get('net', '?')})"
        if p.get("dir", "IN") not in PORT_DIRS:
            errs.append(f"{tag}: dir {p.get('dir')!r} not in {sorted(PORT_DIRS)}")
        if not (isinstance(p.get("net"), str) and p["net"].strip()):
            errs.append(f"ports[{i}]: empty net name")
        elif p["net"] not in net_pins:
            warns.append(f"{tag}: net not used by any pin")
        if not (_num(p.get("x")) and _num(p.get("y"))):
            errs.append(f"{tag}: x/y must be numbers")

    for net in ir.get("auto_ports") or []:
        if net not in net_pins:
            warns.append(f"auto_ports: net {net!r} not used by any pin")

    return errs, warns


def check_devices_live(ir: dict) -> list[str]:
    """Resolve every LCSC id in the live library. Read-only; needs the bridge."""
    from edabridge import ex

    lcsc = sorted({p["lcsc"] for p in ir.get("parts", []) if p.get("lcsc")})
    if not lcsc:
        return []
    # Chunked by COST (2026-09-30, stratos2-comms-v2): one getByLcscIds per id costs ~0.55 s,
    # so ~75 ids plus two personal-library searches (~5 s each) ran past the 60 s client
    # timeout and aborted schgen before the wipe. A BATCHED getByLcscIds resolves 5 ids in
    # ~0.5 s and drops unknown ids from its result, so map the answer back by supplierId.
    # SYS: ids keep their per-id fallback chain, one bridge call each.
    found: dict = {}
    plain = [i for i in lcsc if not i.startswith("SYS:")]
    for k in range(0, len(plain), 25):
        chunk = plain[k:k + 25]
        got = json.loads(ex(
            "const d = await eda.lib_Device.getByLcscIds(" + json.dumps(chunk) + ");"
            "return JSON.stringify((d||[]).map(x => x && x.supplierId));", timeout=60))
        for i in chunk:
            found[i] = i in got
    lcsc = [i for i in lcsc if i.startswith("SYS:")]
    for sid in lcsc:
        found.update(json.loads(ex(_sys_device_code([sid]), timeout=60)))
    return [f"LCSC id {i} does not resolve to a device"
            for i in plain + lcsc if not found.get(i)]


def _sys_device_code(lcsc: list) -> str:
    return (
        "const ids = " + json.dumps(lcsc) + ";"
        "const out = {};"
        "for (const id of ids) {"
        "  try {"
        "    if (id.startsWith('SYS:')) {"
        "      const [u, l] = id.slice(4).split('@');"
        # lib_Device.get THROWS (TypeError reading 'uuid') for a device in a PERSONAL
        # library on V3.2.149 (fracktal_library, 2026-09-17) while search() in that same
        # library returns it and sch_PrimitiveComponent.create accepts the search item --
        # so a device counts as resolved when EITHER path finds it (schgen creates the
        # same way)
        "      let ok = false;"
        "      try { ok = !!(await eda.lib_Device.get(u, l)); } catch(e) { ok = false; }"
        "      if (!ok) { try { const s = await eda.lib_Device.search(u, l);"
        "        ok = !!(s||[]).find(x => x.uuid === u); } catch(e) {} }"
        "      if (!ok) { try { const s = await eda.lib_Device.search('', l, undefined, undefined, 500);"
        "        ok = !!(s||[]).find(x => x.uuid === u); } catch(e) {} }"
        "      out[id] = ok;"
        "    } else {"
        "      const d = await eda.lib_Device.getByLcscIds([id]);"
        "      out[id] = !!(d && d[0]);"
        "    }"
        "  }"
        "  catch(e) { out[id] = false; } }"
        "return JSON.stringify(out);"
    )


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("-")]
    if not args:
        print(__doc__)
        return 2
    ir = json.loads(pathlib.Path(args[0]).read_text(encoding="utf-8"))

    errs, warns = validate(ir)
    if "--live" in argv:
        from edabridge import preflight
        preflight()
        errs += check_devices_live(ir)

    for w in warns:
        print("  warn -", w)
    if errs:
        print(f"FAIL ({len(errs)} error(s)):")
        for e in errs:
            print("  -", e)
        return 1
    n_nets = len({net for p in ir.get("parts", [])
                  for net in (p.get("nets") or {}).values()})
    print(f"PASS -- {len(ir['parts'])} parts, {n_nets} nets"
          + (f", {len(warns)} warning(s)" if warns else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
