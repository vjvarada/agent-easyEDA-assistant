#!/usr/bin/env python3
"""kicadcli.py -- typed wrapper over `kicad-cli` (KiCad 10.0.x), the fork's engine oracle.

The files are the document; `kicad-cli` is the only headless way to ask KiCad's own
engines a question (ERC, DRC, connectivity/netlist, zone fill, exports, 3D render).
Everything here is read-only on the input file except `refill_zones()`, which is the
documented way to persist zone fills headlessly (`pcb drc --refill-zones --save-board`,
verified 2026-09-09: a board with its `filled_polygon` stripped came back filled, and
`pcb export gerbers` does NOT fill on the fly -- an unfilled zone plots as nothing).

JSON report positions: kicad-cli 10.0.6 `sch erc` writes `pos` as sheet mm / 100 while
claiming `coordinate_units: "mm"` (E2: a pin at 45.72 mm reports 0.4572), but `pcb drc`
writes board mm as-is (E2b: a pad at 19.0625 mm reports 19.0625). `erc()` scales by 100,
`drc()` does not, so callers see millimetres from both.

Usage from Python:
    from kicadcli import KicadCli
    k = KicadCli()                         # finds kicad-cli, asserts 10.0.x
    nets = k.netlist("board.kicad_sch")    # {net: ["R1.1", "U1.7", ...]}
    rep  = k.erc("board.kicad_sch")        # Report(violations=[...], ...)
    rep  = k.drc("board.kicad_pcb", schematic_parity=True)
    k.refill_zones("board.kicad_pcb")      # mutates the file
    k.export("gerbers", "board.kicad_pcb", out_dir, layers=[...])
    k.render("board.kicad_pcb", "top.png", side="top", quality="high")
CLI:  python kicadcli.py netlist|erc|drc|refill|render|version <file> [...]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ERC_POS_SCALE = 100.0  # see module docstring
REQUIRED_MAJOR_MINOR = "10.0"


def find_kicad_cli() -> str:
    env = os.environ.get("KICAD_CLI")
    if env and Path(env).exists():
        return env
    cands = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/bin/kicad-cli.exe",
        Path("C:/Program Files/KiCad/10.0/bin/kicad-cli.exe"),
    ]
    for c in cands:
        if c.exists():
            return str(c)
    w = shutil.which("kicad-cli")
    if w:
        return w
    raise FileNotFoundError("kicad-cli not found: install KiCad 10.0.x (winget install KiCad.KiCad) or set KICAD_CLI")


@dataclass
class Item:
    description: str
    x: float
    y: float
    uuid: str | None = None


@dataclass
class Violation:
    type: str
    severity: str
    description: str
    items: list[Item] = field(default_factory=list)
    excluded: bool = False
    sheet: str | None = None


@dataclass
class Report:
    kind: str  # "erc" | "drc"
    source: str
    kicad_version: str
    violations: list[Violation]
    unconnected: list[Violation] = field(default_factory=list)
    parity: list[Violation] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    def count(self, severity: str | None = None) -> int:
        vs = self.violations + self.unconnected + self.parity
        return len([v for v in vs if not v.excluded and (severity is None or v.severity == severity)])

    def by_type(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for v in self.violations + self.unconnected + self.parity:
            if not v.excluded:
                out[v.type] = out.get(v.type, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _viol(v: dict, sheet: str | None = None, scale: float = 1.0) -> Violation:
    return Violation(
        type=v.get("type", "?"), severity=v.get("severity", "?"), description=v.get("description", ""),
        items=[Item(i.get("description", ""), i["pos"]["x"] * scale, i["pos"]["y"] * scale, i.get("uuid"))
               for i in v.get("items", []) if "pos" in i],
        excluded=bool(v.get("excluded", False)), sheet=sheet)


class KicadCli:
    def __init__(self, exe: str | None = None, check_version: bool = True):
        self.exe = exe or find_kicad_cli()
        self.version = self.run(["version"]).strip()
        if check_version and not self.version.startswith(REQUIRED_MAJOR_MINOR):
            raise RuntimeError(f"kicad-cli {self.version} found; this fork is verified against {REQUIRED_MAJOR_MINOR}.x")

    def run(self, args: list[str], cwd: str | None = None, timeout: int = 600) -> str:
        p = subprocess.run([self.exe, *args], capture_output=True, text=True, cwd=cwd, timeout=timeout)
        if p.returncode != 0 and "--exit-code-violations" not in args:
            raise RuntimeError(f"kicad-cli {' '.join(args)} failed ({p.returncode}):\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    # ---- engine questions
    @staticmethod
    def scratch(src: Path, suffix: str) -> Path:
        """Where a report for `src` goes: .tmp/kicadcli/<name><suffix>. Read-only questions (netlist,
        ERC, DRC) must not dirty boards/<b>/ -- the git tree is the checkpoint."""
        d = Path(__file__).resolve().parents[2] / ".tmp" / "kicadcli"
        d.mkdir(parents=True, exist_ok=True)
        return d / (src.stem + suffix)

    def netlist(self, sch: str | os.PathLike, out: str | os.PathLike | None = None) -> dict[str, list[str]]:
        """{net_name: sorted ["REF.PIN", ...]} from KiCad's own connectivity engine."""
        sch = Path(sch)
        out = Path(out) if out else self.scratch(sch, ".net")
        self.run(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch)])
        n = kd.load(out)
        nets: dict[str, list[str]] = {}
        for net in kd.children(kd.first(n, "nets")):
            name = kd.first(net, "name")[1]
            nets[name] = sorted(f"{kd.first(nd, 'ref')[1]}.{kd.first(nd, 'pin')[1]}" for nd in kd.all_(net, "node"))
        return nets

    def netlist_components(self, sch: str | os.PathLike) -> dict[str, dict]:
        """{ref: {value, footprint, lib, part, fields{...}}} from the netlist export."""
        sch = Path(sch)
        out = self.scratch(sch, ".net")
        self.run(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch)])
        n = kd.load(out)
        comps = {}
        for c in kd.children(kd.first(n, "components")):
            ref = kd.first(c, "ref")[1]
            fields = {}
            fl = kd.first(c, "fields")
            if fl:
                for f in kd.all_(fl, "field"):
                    nm = kd.first(f, "name")
                    fields[nm[1] if nm else "?"] = f[1] if len(f) > 1 and not isinstance(f[1], list) else ""
            ls = kd.first(c, "libsource")
            comps[ref] = {
                "value": (kd.first(c, "value") or ["", ""])[1],
                "footprint": (kd.first(c, "footprint") or ["", ""])[1],
                "lib": (kd.first(ls, "lib") or ["", ""])[1] if ls else "",
                "part": (kd.first(ls, "part") or ["", ""])[1] if ls else "",
                "fields": fields,
            }
        return comps

    def erc(self, sch: str | os.PathLike, out: str | os.PathLike | None = None) -> Report:
        sch = Path(sch)
        out = Path(out) if out else self.scratch(sch, ".erc.json")
        self.run(["sch", "erc", "--format", "json", "--severity-all", "-o", str(out), str(sch)])
        rep = json.loads(out.read_text(encoding="utf-8"))
        vs = []
        for sheet in rep.get("sheets", []):
            for v in sheet.get("violations", []):
                vs.append(_viol(v, sheet.get("path"), ERC_POS_SCALE))
        return Report("erc", rep.get("source", str(sch)), rep.get("kicad_version", "?"), vs, raw=rep)

    def drc(self, pcb: str | os.PathLike, out: str | os.PathLike | None = None, schematic_parity: bool = False,
            all_track_errors: bool = False) -> Report:
        pcb = Path(pcb)
        out = Path(out) if out else self.scratch(pcb, ".drc.json")
        args = ["pcb", "drc", "--format", "json", "--severity-all", "-o", str(out)]
        if schematic_parity:
            args.append("--schematic-parity")
        if all_track_errors:
            args.append("--all-track-errors")
        self.run([*args, str(pcb)])
        rep = json.loads(out.read_text(encoding="utf-8"))
        return Report("drc", rep.get("source", str(pcb)), rep.get("kicad_version", "?"),
                      [_viol(v) for v in rep.get("violations", [])],
                      [_viol(v) for v in rep.get("unconnected_items", [])],
                      [_viol(v) for v in rep.get("schematic_parity", [])], raw=rep)

    def refill_zones(self, pcb: str | os.PathLike) -> Report:
        """Fill every zone and SAVE the board (the only headless fill path on 10.x)."""
        pcb = Path(pcb)
        out = self.scratch(pcb, ".refill.drc.json")
        self.run(["pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "--severity-all", "-o", str(out), str(pcb)])
        rep = json.loads(out.read_text(encoding="utf-8"))
        return Report("drc", str(pcb), rep.get("kicad_version", "?"), [_viol(v) for v in rep.get("violations", [])],
                      [_viol(v) for v in rep.get("unconnected_items", [])], raw=rep)

    # ---- exports
    def export(self, what: str, src: str | os.PathLike, out: str | os.PathLike, *extra: str, layers: list[str] | None = None) -> str:
        """`kicad-cli pcb export <what>` / `sch export <what>`; returns stdout."""
        src = Path(src)
        kind = "sch" if src.suffix == ".kicad_sch" else "pcb"
        args = [kind, "export", what, "-o", str(out)]
        if layers:
            args += ["--layers", ",".join(layers)]
        args += list(extra)
        return self.run([*args, str(src)])

    def render(self, pcb: str | os.PathLike, out: str | os.PathLike, side: str = "top", quality: str = "high",
               width: int = 1600, height: int = 900, perspective: bool = True, floor: bool = True, zoom: float | None = None) -> str:
        args = ["pcb", "render", "-o", str(out), "--side", side, "--quality", quality, "-w", str(width), "-h", str(height)]
        if perspective:
            args.append("--perspective")
        if floor:
            args.append("--floor")
        if zoom:
            args += ["--zoom", str(zoom)]
        return self.run([*args, str(pcb)])

    def sch_svg(self, sch: str | os.PathLike, out_dir: str | os.PathLike, black_and_white: bool = False) -> list[Path]:
        args = ["sch", "export", "svg", "-o", str(out_dir), "--exclude-drawing-sheet"]
        if black_and_white:
            args.append("--black-and-white")
        self.run([*args, str(sch)])
        return sorted(Path(out_dir).glob("*.svg"))

    def upgrade(self, path: str | os.PathLike) -> str:
        p = Path(path)
        kind = {".kicad_sch": "sch", ".kicad_pcb": "pcb", ".kicad_sym": "sym", ".kicad_mod": "fp"}[p.suffix]
        return self.run([kind, "upgrade", "--force", str(p)])

    def jobset(self, jobset: str | os.PathLike, output: str | None = None, stop_on_error: bool = True) -> str:
        args = ["jobset", "run", "-f", str(jobset)]
        if output:
            args += ["--output", output]
        if stop_on_error:
            args.append("--stop-on-error")
        return self.run(args)


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["version", "netlist", "erc", "drc", "refill", "render"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--parity", action="store_true")
    a = ap.parse_args()
    k = KicadCli()
    if a.cmd == "version":
        print(k.exe, k.version)
        return 0
    if a.cmd == "netlist":
        nets = k.netlist(a.file)
        for n, pins in sorted(nets.items()):
            print(f"{n:32} {' '.join(pins)}")
        return 0
    if a.cmd in ("erc", "drc", "refill"):
        rep = k.erc(a.file) if a.cmd == "erc" else (k.drc(a.file, schematic_parity=a.parity) if a.cmd == "drc" else k.refill_zones(a.file))
        print(f"{rep.kind} on {rep.source} (KiCad {rep.kicad_version}): {rep.count('error')} errors, {rep.count('warning')} warnings")
        for t, c in rep.by_type().items():
            print(f"  {c:4}  {t}")
        for v in (rep.violations + rep.unconnected + rep.parity)[:40]:
            loc = f" @({v.items[0].x:.2f},{v.items[0].y:.2f})" if v.items else ""
            print(f"  [{v.severity}] {v.type}: {v.description}{loc}")
        return 1 if rep.count("error") else 0
    if a.cmd == "render":
        print(k.render(a.file, a.out or "render.png"))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(_main())
