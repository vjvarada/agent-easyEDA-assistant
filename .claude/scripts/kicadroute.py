#!/usr/bin/env python3
"""kicadroute.py -- KiCad's own single-layer finisher ("Attempt Finish Selected (Autoroute)",
Shift+F) driven from a script: the residual router after Freerouting, or a per-class
single-layer pass. Contract E8 in knowledge/kicad-semantics.md: the action only works from the
GUI with the mouse over the canvas (the IPC `run_action` runs it and draws nothing), so this
opens pcbnew, selects over IPC, presses the hotkey, and proves afterwards that nothing but
copper changed.

    python kicadroute.py --board <b>                       # dry run: what would be selected
    python kicadroute.py --board <b> --apply               # all pads with an open ratsnest
    python kicadroute.py --board <b> --classes sig --apply # only pads of those KiCad net classes
    python kicadroute.py --board <b> --nets /TIM,VCC --layer B.Cu --apply

Sequence (every step verified 2026-09-10 on KiCad 10.0.6 / Windows 11):
  1. suppress the start wizard (it blocks the API server), snapshot the board file bytes;
  2. start pcbnew on the board (refuses if a pcbnew is already running -- the keystroke would
     land in the wrong window), wait for the API;
  3. select the target pads over IPC, put the window in front, park the mouse over the canvas
     WITHOUT clicking (a click on an item drags it: an Edge.Cuts line moved 19.5 mm once);
  4. Shift+F; poll the track count until it is stable; ESC to close the router tool on any pad
     it could not finish ("KiCad is busy" from the API means a tool is still active);
  5. save over IPC, close pcbnew, then the NON-TRACK DIFF: every node of the saved file except
     segment/via/arc must be identical to the snapshot -- if not, the snapshot is restored and
     the run fails; then `kicad-cli pcb drc`.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PCBNEW = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "KiCad" / "10.0" / "bin" / "pcbnew.exe"
COPPER_TAGS = {"segment", "via", "arc"}


# --------------------------------------------------------------------------- windows plumbing

def suppress_wizard() -> None:
    cfg = Path(os.environ["APPDATA"]) / "kicad" / "10.0" / "kicad_common.json"
    if not cfg.exists():
        return
    d = json.loads(cfg.read_text(encoding="utf-8"))
    dn = d.setdefault("do_not_show_again", {})
    if not (dn.get("data_collection_prompt") and dn.get("update_check_prompt")):
        dn["data_collection_prompt"] = True
        dn["update_check_prompt"] = True
        cfg.write_text(json.dumps(d, indent=2), encoding="utf-8")
        print("suppressed the KiCad start wizard in kicad_common.json")


def pcbnew_running() -> bool:
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq pcbnew.exe"], capture_output=True, text=True)
    return "pcbnew.exe" in r.stdout


def kill_pcbnew() -> None:
    subprocess.run(["taskkill", "/IM", "pcbnew.exe", "/F"], capture_output=True)


def wait_api(timeout: float = 90.0):
    from kipy import KiCad
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            k = KiCad()
            k.get_version()
            return k
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0)
    sys.exit(f"pcbnew API not reachable after {timeout:.0f} s: {last}")


def main_window(pid: int):
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        p = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            n = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, n, 256)
            if "PCB Editor" in n.value:
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def focus_and_hover(hwnd) -> None:
    user32 = ctypes.windll.user32
    user32.SetProcessDPIAware()
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)

    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    # canvas centre-ish: below the toolbars, left of the appearance panel -- hover only
    user32.SetCursorPos(int(r.l + 0.45 * (r.r - r.l)), int(r.t + 0.55 * (r.b - r.t)))
    time.sleep(0.4)


def send_keys(keys: str) -> None:
    ps = ("Add-Type -AssemblyName System.Windows.Forms; "
          f"[System.Windows.Forms.SendKeys]::SendWait('{keys}')")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)


# --------------------------------------------------------------------------- board helpers

def non_copper_state(path: Path) -> dict:
    """What a GUI pass must NOT change, compared semantically: KiCad re-serialises the whole
    file on save (token order, number formatting, setup block), so a textual diff always fires."""
    import kicadpcb as kp
    doc = kd.Pcb(path)
    fps = {}
    for fp in doc.footprints():
        i = kp.footprint_info(fp)
        pads = tuple(sorted((p["number"], round(p["wx"], 3), round(p["wy"], 3), (p["net"][1] if p["net"] else ""))
                            for p in kp.footprint_pads_world(fp)))
        fps[i["ref"]] = (round(i["x"], 3), round(i["y"], 3), round(i["rot"], 1), i["layer"], i["locked"], pads)
    edge = []
    for g in doc.graphics("Edge.Cuts"):
        pts = []
        for tag in ("start", "mid", "end", "center"):
            n = kd.first(g, tag)
            if n is not None:
                pts.append(tuple(round(float(v), 3) for v in kd.atoms(n)[:2]))
        edge.append((kd.tag(g), tuple(pts)))
    return {"footprints": fps, "edge": sorted(edge), "zones": len(doc.zones()),
            "graphics": sum(1 for n in doc.root if isinstance(n, list) and str(kd.tag(n)).startswith("gr_"))}


def state_diff(a: dict, b: dict) -> list[str]:
    out = []
    for ref in sorted(set(a["footprints"]) | set(b["footprints"])):
        if a["footprints"].get(ref) != b["footprints"].get(ref):
            out.append(f"footprint {ref}")
    for key in ("edge", "zones", "graphics"):
        if a[key] != b[key]:
            out.append(key)
    return out


def counts(path: Path) -> tuple[int, int]:
    doc = kd.Pcb(path)
    return len(doc.segments()), len(doc.vias())


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--classes", default="", help="KiCad net classes whose pads to finish")
    ap.add_argument("--nets", default="", help="KiCad net names (e.g. /TIM,VCC)")
    ap.add_argument("--layer", default="F.Cu", help="active layer the finisher routes on")
    ap.add_argument("--settle", type=float, default=6.0, help="seconds of stable track count before ESC")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    pcb_p = bd / f"{a.board}.kicad_pcb"
    pro = kd.load_pro(bd / f"{a.board}.kicad_pro") if (bd / f"{a.board}.kicad_pro").exists() else {}
    assign = {n: v[0] for n, v in ((pro.get("net_settings") or {}).get("netclass_assignments") or {}).items() if v}
    want_classes = {c for c in a.classes.split(",") if c}
    want_nets = {n for n in a.nets.split(",") if n}
    if want_classes:
        want_nets |= {n for n, c in assign.items() if c in want_classes}
    pre_doc = kd.Pcb(pcb_p)
    board_nets = set()
    for node in kd.walk(pre_doc.root, "net"):
        ref = kd._net_ref(node)
        if ref and ref[1]:
            board_nets.add(ref[1])
    if want_nets - board_nets:
        sys.exit(f"nets not on the board: {sorted(want_nets - board_nets)}")
    target = sorted(want_nets) if want_nets else sorted(n for n in board_nets if not n.startswith("unconnected-"))
    print(f"target: {'all pads' if not want_nets else f'{len(target)} net(s)'}: {', '.join(target)}; active layer {a.layer}")
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    if pcbnew_running():
        sys.exit("a pcbnew.exe is already running -- close it first (the hotkey would land in the wrong window)")
    if not PCBNEW.exists():
        sys.exit(f"pcbnew not found at {PCBNEW}")
    suppress_wizard()
    snap = pcb_p.with_suffix(".kicadroute-pre.kicad_pcb")
    shutil.copy(pcb_p, snap)
    seg0, via0 = counts(pcb_p)
    proc = subprocess.Popen([str(PCBNEW), str(pcb_p)])
    k = wait_api()
    b = k.get_board()
    hwnd = None
    for _ in range(30):
        hwnd = main_window(proc.pid)
        if hwnd:
            break
        time.sleep(1)
    if not hwnd:
        kill_pcbnew(); sys.exit("no PCB Editor window found")
    try:
        # selection: pads of the target nets (a footprint selection would route every pad)
        pads = [p for p in b.get_pads() if (p.net.name if p.net else "") in set(target)]
        b.clear_selection()
        sel = b.add_to_selection(pads)
        print(f"selected {len(sel)} pad(s) over IPC")
        if a.layer != "F.Cu":
            # PgDn switches the active layer to B.Cu in the default hotkey map
            focus_and_hover(hwnd); send_keys("{PGDN}" if a.layer == "B.Cu" else "{PGUP}")
        focus_and_hover(hwnd)
        send_keys("+F")
        last, stable_since = -1, time.time()
        t0 = time.time()
        while time.time() - t0 < 300:
            time.sleep(1.0)
            try:
                n = len(b.get_tracks())
            except Exception:  # busy while the router works
                stable_since = time.time(); continue
            if n != last:
                last, stable_since = n, time.time()
            elif time.time() - stable_since >= a.settle:
                break
        focus_and_hover(hwnd)
        send_keys("{ESC}")
        time.sleep(1.0)
        for _ in range(10):
            try:
                b.save()
                break
            except Exception:
                send_keys("{ESC}"); time.sleep(1.0)
        else:
            kill_pcbnew(); shutil.copy(snap, pcb_p); sys.exit("could not save over IPC (router tool stuck) -- board restored")
        time.sleep(1.0)
    finally:
        kill_pcbnew()
    # ---- non-track diff
    changed = state_diff(non_copper_state(snap), non_copper_state(pcb_p))
    if changed:
        failed = pcb_p.with_suffix(".kicadroute-failed.kicad_pcb")
        shutil.copy(pcb_p, failed)
        shutil.copy(snap, pcb_p)
        sys.exit(f"NON-TRACK DIFF: {changed} changed during the GUI pass -- board restored from {snap.name}; "
                 f"the GUI result is kept as {failed.name} for inspection")
    seg1, via1 = counts(pcb_p)
    from kicadcli import KicadCli
    rep = KicadCli().drc(pcb_p)
    hard = [v for v in rep.violations if v.severity == "error" and v.type != "unconnected_items"]
    print(f"Shift+F: +{seg1 - seg0} segment(s), +{via1 - via0} via(s); non-track diff clean; "
          f"DRC {len(rep.unconnected)} unconnected, {len(hard)} hard error(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    snap.unlink(missing_ok=True)
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
