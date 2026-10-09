#!/usr/bin/env python3
"""refcite.py - make every reference figure traceable to the document it came from.

A rendered page in a block folder is unverifiable on its own: a reader cannot tell
which datasheet it came from, which revision, or which page, so they cannot check
it. This copies the SOURCE PDF into the block folder beside its figure, records
page + revision + sha256 in `sources.json`, and emits the provenance table that
each block README carries.

    python .claude/scripts/refcite.py --board stratos2-avionics          # populate
    python .claude/scripts/refcite.py --board stratos2-avionics --check  # verify only

The per-block `sources.json` is the tracked record; the copied PDF is a build
product (gitignored) that this script restores byte-identically, checked against
the sha256 in the board's datasheet database.

Figure filenames encode their own origin by convention:
    <slug>-<what-it-is>-p<page>.png
so `--check` can flag a figure with no declared source rather than trusting that
the folder was curated correctly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BOARDS = ROOT / "boards"

# figure stem -> (datasheet slug, page, human document id)
# Page is the PDF page the render came from; doc id is what a citation must name.
FIGURES = {
    "pico2-fig7-powerchain-p15":                    ("raspberry-pi-pico-2", 16, "Raspberry Pi Pico 2 datasheet, Fig 7 (powerchain)"),
    "pico2-fig8-power-oring-schottky-p16":          ("raspberry-pi-pico-2", 17, "Raspberry Pi Pico 2 datasheet, S5.5 Fig 8 (power ORing, Schottky)"),
    "pico2-fig9-power-oring-pfet-p17":              ("raspberry-pi-pico-2", 18, "Raspberry Pi Pico 2 datasheet, S5.5 Fig 9 (power ORing, P-FET)"),
    "bmi088-fig8-spi-connection-p53":               ("bmi088", 53, "BMI088 datasheet rev 1.9, Fig 8 (SPI connection)"),
    "bmi088-table14-pin-modes-p52":                 ("bmi088", 52, "BMI088 datasheet rev 1.9, Table 14 (pin description)"),
    "ds3231-typical-operating-circuit-p1":          ("ds3231sn", 1, "DS3231 datasheet 19-5170 rev 7, Typical Operating Circuit"),
    "sn65hvd230-fig28-29-can-node-and-network-p19": ("sn65hvd230", 19, "SN65HVD230 datasheet SLOS346K, Fig 28/29 (CAN node, CAN network)"),
    "ublox-UBX-15030289-fig26-active-antenna-biasT-p21": ("ublox-gnss-antennas", 21, "u-blox GNSS Antennas app note UBX-15030289 R03, Fig 26"),
    "ublox-UBX-15030289-fig27-mechanical-switch-p22":    ("ublox-gnss-antennas", 22, "u-blox GNSS Antennas app note UBX-15030289 R03, Fig 27"),
    "max-m10s-table12-13-electrical-p12":           ("max-m10s", 12, "MAX-M10S datasheet UBX-20035208 R03, Table 12/13 + footnote 22"),
    "max-m10s-pinout-p9":                           ("max-m10s", 9, "MAX-M10S datasheet UBX-20035208 R03, pin functions"),
    "ms5611-application-circuit-p14":               ("ms5611", 14, "MS5611-01BA datasheet, Application Circuit"),
    "sht31-typical-application-p8":                 ("sht31-dis-b", 8, "SHT31-DIS datasheet, typical application circuit"),
    "ads1115-application-information-p23":          ("ads1115", 23, "ADS1115 datasheet, Absolute Maximum Ratings / Application Information"),
    "mmc5983ma-connection-diagram-p10":             ("mmc5983ma", 10, "MMC5983MA datasheet, pin table + connection diagrams"),
    "ws2812b-typical-application-p4":               ("ws2812b", 4, "WS2812B V5 datasheet, Typical Application Circuit"),
    # --- stratos2-pdb: the reference circuit each power block was designed from.
    # Every one of these was rendered from the PDF page named here and LOOKED at
    # before being cited -- captions in the converted markdown sit on the wrong
    # side of their image often enough that the caption alone is not evidence
    # (the TPS26631 "9.2 Typical Application" page is a system block diagram, and
    #  the AP63205 image labelled Figure 20 in the text is in fact Figure 21).
    "lmr33630addar-example-application-circuit-400khz-p18": ("lmr33630addar", 18, "LMR33630 datasheet SNVSAQ9F, Fig 9-1 (Example Application Circuit, 400 kHz)"),
    "tps54560ddar-typical-application-p24":         ("tps54560ddar", 24, "TPS54560 datasheet SLVSCM3, S8.2 (Typical Application)"),
    "ap63205wu-7-typical-application-circuit-p9":   ("ap63205wu-7", 9, "AP63205 datasheet, Fig 21 (Typical Application Circuit of AP63203/AP63205)"),
    "tps25942arvcr-typical-application-active-oring-p30": ("tps25942arvcr", 30, "TPS25942 datasheet SLVSCS4, Fig 55 (Typical Application Schematics: Active ORing)"),
    "tps26631pwpr-efuse-input-protection-circuit-p31": ("tps26631pwpr", 31, "TPS26631 datasheet SLVSFE6, Fig 9-2 (24-V, 2-A eFuse Input Protection Circuit)"),
    "ina226aidgsr-typical-application-p28":         ("ina226aidgsr", 28, "INA226 datasheet SBOS547, S8.2 (Typical Application)"),
    "lm74610qdgkrq1-typical-application-p12":       ("lm74610qdgkrq1", 12, "LM74610-Q1 datasheet SNOSCZ4, S8.2 Fig 12 (Typical Application)"),
    "sn65hvd230dr-typical-can-node-p26":            ("sn65hvd230dr", 26, "SN65HVD230 datasheet SLOS346, Fig 36 (Details of a Typical CAN Node)"),
    "sn65hvd230dr-can-network-termination-p26":     ("sn65hvd230dr", 26, "SN65HVD230 datasheet SLOS346, Fig 37 (typical CAN network, 120 ohm at each end)"),
    "usblc6-2sc6-functional-diagram-p1":            ("usblc6-2sc6", 1, "USBLC6-2SC6 datasheet DS2764, Fig 1 (functional diagram)"),
}


def hw_dir(board: str) -> Path:
    real = (BOARDS / board).resolve()
    for parent in real.parents:
        if parent.name == "hardware":
            return parent
    return real


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--check", action="store_true",
                    help="verify only: no copying, non-zero exit if anything is untraceable")
    a = ap.parse_args()

    hw = hw_dir(a.board)
    rc = hw / "reference-circuits"
    ds = hw / "datasheets"
    if not rc.is_dir():
        sys.exit(f"no reference-circuits under {hw}")

    known = json.loads((ds / "sources.json").read_text(encoding="utf-8")) \
        if (ds / "sources.json").exists() else {}
    hashes = known.get("sha256", {})
    urls = {}
    for _code, (slug, _label, url) in known.get("parts", {}).items():
        if url:
            urls.setdefault(slug, url)
    for slug, (_label, url) in known.get("reference_docs", {}).items():
        urls.setdefault(slug, url)

    problems, copied, blocks = [], 0, 0
    for folder in sorted(p for p in rc.iterdir() if p.is_dir()):
        figs = sorted(folder.glob("*.png"))
        if not figs:
            continue
        blocks += 1
        entries = {}
        for fig in figs:
            meta = FIGURES.get(fig.stem)
            if not meta:
                problems.append(f"{folder.name}/{fig.name}: no declared source "
                                f"(add it to FIGURES in refcite.py)")
                continue
            slug, page, doc = meta
            src = ds / "pdf" / f"{slug}.pdf"
            dest = folder / f"{slug}.pdf"
            if not src.exists():
                problems.append(f"{folder.name}: {slug}.pdf missing from the datasheet "
                                f"database - run dsdb.py build --board {a.board}")
            elif a.check:
                if not dest.exists():
                    problems.append(f"{folder.name}: {slug}.pdf not copied into the folder")
                elif sha256(dest) != hashes.get(slug, sha256(dest)):
                    problems.append(f"{folder.name}: {slug}.pdf differs from the "
                                    f"recorded sha256 - the vendor may have re-issued it")
            elif not dest.exists() or sha256(dest) != sha256(src):
                shutil.copy2(src, dest)
                copied += 1
            entries[fig.name] = {
                "source_pdf": f"{slug}.pdf",
                "page": page,
                "document": doc,
                "sha256": hashes.get(slug),
                "url": urls.get(slug),
            }
        if entries and not a.check:
            (folder / "sources.json").write_text(
                json.dumps({
                    "_note": "Every figure in this folder, and the exact document it was "
                             "rendered from. The PDF is copied here so a reader can open "
                             "it and check the page; it is gitignored and restored by "
                             "`python .claude/scripts/refcite.py --board <board>`. "
                             "sha256 pins the revision the citation was made against.",
                    "figures": entries,
                }, indent=2), encoding="utf-8")

    verb = "checked" if a.check else "populated"
    print(f"{verb} {blocks} block folder(s) with figures; {copied} PDF(s) copied")
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for p in problems:
            print("  -", p)
        return 1
    print("every figure traces to a declared source document")
    return 0


if __name__ == "__main__":
    sys.exit(main())
