"""Pin-function normalisation and electrical rule checks.

This is the safety core of the swap. Everything else is bookkeeping: the only
thing that actually prevents a wrong swap is refusing to map two pins onto each
other unless we can name the *function* they both serve.

Rule of the house: a swap is mapped by FUNCTION, never by pad number and never
by physical position. Two connectors can both number a pad `6` and mean
completely different things.
"""
from __future__ import annotations

import re

# Canonical function -> the spellings vendors actually use.
# Order matters: the first canonical whose alias list matches wins, so put the
# specific names (CC1) ahead of the generic ones (CC).
ALIASES: list[tuple[str, list[str]]] = [
    ("D+", ["D+", "DP", "DPLUS", "D_P", "USBDP", "USB_DP", "USB_D+", "USBD+",
            "DP1", "DP2", "AD+", "BD+", "ADP", "BDP", "TXP", "USB_DP1", "USB_DP2"]),
    ("D-", ["D-", "DM", "DN", "DMINUS", "D_N", "D_M", "USBDM", "USB_DM", "USB_D-",
            "USBD-", "DN1", "DN2", "AD-", "BD-", "ADM", "BDM", "TXN",
            "USB_DM1", "USB_DM2"]),
    ("CC1", ["CC1", "ACC", "CC1_A5"]),
    ("CC2", ["CC2", "BCC", "CC2_B5"]),
    ("CC", ["CC"]),
    ("SBU1", ["SBU1", "SBU_1", "ASBU"]),
    ("SBU2", ["SBU2", "SBU_2", "BSBU"]),
    ("VBUS", ["VBUS", "VBUS1", "VBUS2", "VBUS3", "VBUS4", "BUS", "VCC", "VDD",
              "5V", "+5V", "V+", "PWR", "POWER"]),
    ("GND", ["GND", "GND1", "GND2", "GND3", "GND4", "VSS", "AGND", "DGND", "0V"]),
    # EH = "earth/housing", what Korean Hroparts call the Type-C shell tabs.
    ("SHLD", ["SHLD", "SHIELD", "SHELL", "CASE", "CHASSIS", "MH", "MP", "MTG",
              "MOUNT", "GNDSHIELD", "GND_SHIELD", "EARTH", "FG", "PE", "EH",
              "EGND", "PGND", "SGND", "USB_SHIELD", "HOUSING"]),
    ("VCONN", ["VCONN"]),

    # --- CAN transceivers -------------------------------------------------
    # NOTE on pin 5: VIO and VREF are deliberately NOT aliased to each other.
    # They are different functions on different chips -- VIO is a supply INPUT
    # that sets the logic-level domain (TJA1051T/3, TCAN1051, MCP2562), VREF
    # is an OUTPUT sitting at VCC/2 (SN65HVD230), and SPLIT likewise. Treating
    # them as interchangeable is exactly the mistake that put a 5 V-only part
    # on this board. Let the mismatch surface and decide it consciously.
    ("TXD", ["TXD", "TX", "CANTX", "CAN_TX", "D"]),
    ("RXD", ["RXD", "RX", "CANRX", "CAN_RX", "R"]),
    ("CANH", ["CANH", "CAN_H", "CANHIGH", "CAN_HIGH", "H"]),
    ("CANL", ["CANL", "CAN_L", "CANLOW", "CAN_LOW", "L"]),
    ("VIO", ["VIO", "VDDIO", "IOVDD", "VLOGIC", "VL"]),
    ("VREF", ["VREF", "SPLIT", "VSPLIT", "V_SPLIT"]),
    # Mode-select: tie LOW for normal high-speed operation on all of these.
    ("MODE", ["S", "STB", "STBY", "SILENT", "RS", "SHDN", "MODE", "EN"]),
]

_ALIAS_TO_FUNC = {a: fn for fn, al in ALIASES for a in al}

# Functions that legitimately appear on several pins of one part, all of which
# must carry the SAME net. On a USB 2.0 Type-C receptacle both D+ pins are tied
# together and both D- pins are tied together -- that is by design, not an error.
MULTI_PIN_OK = {"D+", "D-", "VBUS", "GND", "SHLD"}

# Pairs that must never end up sharing a net. This is the check that catches the
# single most common and most expensive USB-C mistake.
MUST_DIFFER = [
    ("D+", "D-"),
    ("VBUS", "GND"),
    ("CC1", "CC2"),
    ("VBUS", "D+"),
    ("VBUS", "D-"),
    # CAN: shorting the differential pair kills the whole bus, and TXD tied to
    # RXD is a self-listening loop that looks alive and carries nothing.
    ("CANH", "CANL"),
    ("TXD", "RXD"),
    ("CANH", "GND"),
    ("CANL", "GND"),
]


# Which pin functions a given net may legitimately land on.
# Keyed by net name pattern -> set of acceptable functions.
#
# SHLD on GND is the case worth spelling out: a connector shell tied straight to
# ground is correct practice on a single-ground board, and an earlier version of
# this checker flagged it as an error. A shell may also sit on its own net when
# chassis and signal ground are deliberately separated.
NET_RULES: list[tuple[str, set[str]]] = [
    (r"^(GND|AGND|DGND|VSS|GROUND)\d*$", {"GND", "SHLD"}),
    (r"^(VBUS|VCC|VDD|\+?5V|\+?3V3|\+?3\.3V)\d*$", {"VBUS"}),
    (r"D\+|DP|USB\d*_P", {"D+"}),
    (r"D-|DM|DN|USB\d*_N", {"D-"}),
    (r"CC1", {"CC1", "CC"}),
    (r"CC2", {"CC2", "CC"}),
    (r"SBU1", {"SBU1"}),
    (r"SBU2", {"SBU2"}),
]


def NET_FUNCTION_OK(net: str, function: str) -> bool:  # noqa: N802
    """May a pin of `function` legitimately be connected to `net`?

    Unknown nets are permitted on any pin -- this check exists to catch
    definite errors (D+ on a D- net), not to police naming conventions.
    """
    if not net or not function:
        return True
    n = str(net).strip().upper()
    for pat, allowed in NET_RULES:
        if re.search(pat, n):
            return function in allowed
    return True


def normalise(pin_name: str) -> str | None:
    """Map a raw pin name to a canonical function, or None if unrecognised."""
    if pin_name is None:
        return None
    s = str(pin_name).strip().upper()
    if not s:
        return None
    # strip decoration: "A6(DP1)" -> "A6 DP1", "USB_D+/1" -> "USB_D+ 1"
    s = s.replace("（", "(").replace("）", ")")
    tokens = [t for t in re.split(r"[\s()\[\]{}/,;:]+", s) if t]
    # try whole string first, then each token, longest token first
    for cand in [s] + sorted(tokens, key=len, reverse=True):
        c = cand.strip()
        if c in _ALIAS_TO_FUNC:
            return _ALIAS_TO_FUNC[c]
        # tolerate a leading Type-C row letter: A6/B7 style prefixes
        m = re.fullmatch(r"[AB](\d{1,2})", c)
        if m:
            continue
        c2 = re.sub(r"[^A-Z0-9+\-_]", "", c)
        if c2 in _ALIAS_TO_FUNC:
            return _ALIAS_TO_FUNC[c2]
    return None


def build_function_nets(pads: list[dict]) -> tuple[dict[str, set], list[str]]:
    """function -> {nets seen on it} for the OLD part, plus ambiguity warnings.

    `pads` items need keys: number, name (may be None), net (may be '').
    """
    fn_nets: dict[str, set] = {}
    warnings: list[str] = []
    for p in pads:
        fn = p.get("function")
        if not fn:
            continue
        net = (p.get("net") or "").strip()
        if not net:
            continue
        fn_nets.setdefault(fn, set()).add(net)
    for fn, nets in sorted(fn_nets.items()):
        if len(nets) > 1:
            warnings.append(
                f"function {fn} carries {len(nets)} different nets on the old "
                f"part ({', '.join(sorted(nets))}) -- cannot map automatically"
            )
    return fn_nets, warnings


def check_rules(assignments: list[dict]) -> tuple[list[str], list[str]]:
    """Electrical sanity check on the proposed new pad->net assignment.

    Returns (errors, warnings). Errors must block an apply.
    `assignments` items need keys: number, name, function, net.
    """
    errors: list[str] = []
    warnings: list[str] = []

    # function -> nets it would receive
    fn_nets: dict[str, set] = {}
    for a in assignments:
        fn = a.get("function")
        net = (a.get("net") or "").strip()
        if fn and net:
            fn_nets.setdefault(fn, set()).add(net)

    # 1. no two functions that must differ may share a net
    for f1, f2 in MUST_DIFFER:
        shared = fn_nets.get(f1, set()) & fn_nets.get(f2, set())
        if shared:
            errors.append(
                f"{f1} and {f2} would both be connected to {', '.join(sorted(shared))} "
                f"-- these must never share a net"
            )

    # 2. a function that is not multi-pin must not be split across nets
    for fn, nets in sorted(fn_nets.items()):
        if len(nets) > 1 and fn not in MULTI_PIN_OK:
            errors.append(
                f"{fn} would be split across {len(nets)} nets "
                f"({', '.join(sorted(nets))}) -- it should have exactly one"
            )

    # 3. USB-C specific: CC pins need pulldowns or the port never gets VBUS
    for cc in ("CC1", "CC2", "CC"):
        if any(a.get("function") == cc for a in assignments):
            if not fn_nets.get(cc):
                warnings.append(
                    f"{cc} has no net. A USB-C sink needs a 5.1k pulldown on each "
                    f"CC pin, or a C-to-C cable will never deliver VBUS "
                    f"(A-to-C cables still work, which is how this hides)."
                )

    # 4. shield floating
    if any(a.get("function") == "SHLD" for a in assignments) and not fn_nets.get("SHLD"):
        warnings.append(
            "shield/shell pins have no net -- normally tied to GND (directly on a "
            "single-ground board, or via 1M || 4.7nF when chassis and signal "
            "ground are kept separate)."
        )

    # 5. pins we could not classify at all
    unknown = sorted({
        str(a.get("name")) for a in assignments
        if not a.get("function") and (a.get("net") or "").strip()
    })
    if unknown:
        warnings.append(
            f"unrecognised pin name(s) carrying a net: {', '.join(unknown)} -- "
            f"mapped by explicit override only, verify by hand"
        )
    return errors, warnings
