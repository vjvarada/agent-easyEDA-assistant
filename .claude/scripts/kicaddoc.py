#!/usr/bin/env python3
"""kicaddoc.py -- the KiCad s-expression document layer (the KiCad fork's `edabridge`).

KiCad's own file formats ARE the automation surface: `.kicad_sch`, `.kicad_pcb`,
`.kicad_sym`, `.kicad_mod`, `.kicad_dru` are s-expressions and `.kicad_pro` is JSON.
No third-party Python library tracks the KiCad 10.0 tokens (kiutils / kicad-skip
stopped in 2024; kicad-sch-api is verified on 7/8 only), so this module owns a
LOSSLESS tree: every token is kept, unknown tokens pass through untouched, and the
writer emits KiCad's own layout (tab-indented, one sub-list per line) so diffs against
a KiCad-saved file stay small.

Token model (the one distinction that matters when writing):
    Sym      unquoted token   (yes, no, smd, F.Cu, 0x000000af, hide ...)
    str      quoted string    ("R1", "Device:R", uuids, property values ...)
    int/float numbers         (unquoted; formatted with <= 6 decimals, -0 -> 0)
A quoted "1" and an unquoted 1 are DIFFERENT tokens to KiCad (pad numbers are quoted,
coordinates are not). Never build a node from a bare Python string where KiCad wants a
symbol, and never pass a number where KiCad wants a quoted string.

Node model: a plain Python list whose first element is a Sym (the tag). Helpers:
    tag(n) / atoms(n) / children(n)
    first(n, "at")           -> first child list with that tag (or None)
    all_(n, "pin")           -> every child list with that tag
    walk(n, "segment")       -> every descendant list with that tag (depth-first)
    set_atoms(n, [..])       -> replace the atom prefix, keep the child lists

Document helpers (thin, grow as the fork needs them):
    load(path) / dumps(node) / save(path, node)   -- save is atomic (tmp + replace)
    Sch(path) / Pcb(path) / SymLib(path) / Footprint(path)  -- typed wrappers with
    the accessors the fork's scripts use; each keeps `.root` for anything else.

Verified 2026-09-09 against KiCad 10.0.6 (`.kicad_sch` 20260306, `.kicad_pcb`
20260206, `.kicad_sym` 20251024): parse -> dumps -> parse is identity on the ecc83
demo after `kicad-cli ... upgrade`, and `kicad-cli sch erc` / `pcb drc` accept the
re-written files. The proof is `kicaddoc.py --roundtrip <file>`.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import uuid as _uuid
from pathlib import Path
from typing import Any, Iterator

# --------------------------------------------------------------------------- tokens


class Sym(str):
    """An unquoted s-expression token. `Sym("yes") != "yes"` in intent, though equal as str."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Sym({str.__repr__(self)})"


_NUM_RE = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")


def _atom(tok: str) -> Any:
    if _NUM_RE.match(tok):
        if "." in tok or "e" in tok or "E" in tok:
            return float(tok)
        return int(tok)
    return Sym(tok)


# --------------------------------------------------------------------------- parser


def parse(text: str) -> list:
    """Parse one s-expression document. Returns the root list."""
    i, n = 0, len(text)
    stack: list[list] = []
    root: list | None = None
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "(":
            node: list = []
            if stack:
                stack[-1].append(node)
            stack.append(node)
            i += 1
        elif c == ")":
            node = stack.pop()
            if not stack:
                root = node
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < n:
                ch = text[j]
                if ch == "\\":
                    nxt = text[j + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
                    j += 2
                elif ch == '"':
                    break
                else:
                    buf.append(ch)
                    j += 1
            if not stack:
                raise ValueError("string outside any list")
            stack[-1].append("".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in " \t\r\n()\"":
                j += 1
            if not stack:
                raise ValueError(f"atom outside any list at {i}")
            stack[-1].append(_atom(text[i:j]))
            i = j
    if stack:
        raise ValueError("unbalanced parentheses (missing ')')")
    if root is None:
        raise ValueError("empty document")
    return root


# --------------------------------------------------------------------------- writer


def _fmt_num(v: float | int) -> str:
    if isinstance(v, bool):  # never expected, but keep it from printing True
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if abs(v) < 5e-7:
        return "0"
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    if s in ("-0", ""):
        s = "0"
    return s


def _fmt_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _fmt_atom(a: Any) -> str:
    if isinstance(a, Sym):
        return str(a)
    if isinstance(a, str):
        return _fmt_str(a)
    if isinstance(a, (int, float)):
        return _fmt_num(a)
    raise TypeError(f"cannot format {a!r} ({type(a).__name__}) as an s-expression atom")


# Tags whose child lists KiCad keeps on one line (pure cosmetics; keeps diffs small).
_INLINE_CHILD_TAGS = {"pts"}


def dumps(node: list, indent: int = 0) -> str:
    out: list[str] = []
    _dump(node, indent, out)
    return "".join(out) + "\n"


def _dump(node: list, indent: int, out: list[str]) -> None:
    tab = "\t" * indent
    head = [a for a in node if not isinstance(a, list)]
    kids = [a for a in node if isinstance(a, list)]
    out.append(tab + "(" + " ".join(_fmt_atom(a) for a in head))
    if not kids:
        out.append(")")
        return
    if node and node[0] in _INLINE_CHILD_TAGS:
        out.append("\n" + "\t" * (indent + 1))
        out.append(" ".join("(" + " ".join(_fmt_atom(a) for a in k) + ")" for k in kids))
        out.append("\n" + tab + ")")
        return
    for k in kids:
        out.append("\n")
        _dump(k, indent + 1, out)
    out.append("\n" + tab + ")")


def load(path: str | os.PathLike) -> list:
    return parse(Path(path).read_text(encoding="utf-8"))


def _journal(path: Path, text: str) -> None:
    """Record the pre-image of a board write. The import is lazy and every failure is swallowed: the
    journal is a convenience and must never be able to break a write."""
    if path.suffix not in (".kicad_pcb", ".kicad_sch") or os.environ.get("KICAD_NO_BOARDLOG"):
        return
    try:
        import boardlog_k
        boardlog_k.record(path, text)
    except Exception:
        pass


def save(path: str | os.PathLike, node: list) -> None:
    """Atomic write: temp file in the same directory, fsync, replace.

    A write to a board or sheet under `boards/` also journals its PRE-image, so `boardlog_k` can say
    afterwards what the write actually changed. The hook lives here because EVERY tool writes through
    this one function, and a change nobody planned to check is exactly the kind that ships."""
    p = Path(path)
    text = dumps(node)
    _journal(p, text)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# --------------------------------------------------------------------------- tree helpers


def tag(n: list) -> str | None:
    return str(n[0]) if n and isinstance(n[0], Sym) else None


def atoms(n: list) -> list:
    return [a for a in n[1:] if not isinstance(a, list)]


def children(n: list) -> list[list]:
    return [a for a in n if isinstance(a, list)]


def first(n: list, t: str) -> list | None:
    for a in n:
        if isinstance(a, list) and a and a[0] == t:
            return a
    return None


def all_(n: list, t: str) -> list[list]:
    return [a for a in n if isinstance(a, list) and a and a[0] == t]


def walk(n: list, t: str | None = None) -> Iterator[list]:
    for a in n:
        if isinstance(a, list):
            if t is None or (a and a[0] == t):
                yield a
            yield from walk(a, t)


def set_atoms(n: list, new_atoms: list) -> None:
    kids = children(n)
    n[:] = [n[0], *new_atoms, *kids]


def set_child(n: list, child: list) -> None:
    """Replace the first child with `child`'s tag, or append."""
    for i, a in enumerate(n):
        if isinstance(a, list) and a and a[0] == child[0]:
            n[i] = child
            return
    n.append(child)


def remove_children(n: list, t: str) -> int:
    before = len(n)
    n[:] = [a for a in n if not (isinstance(a, list) and a and a[0] == t)]
    return before - len(n)


def deepcopy(n: Any) -> Any:
    """Deep copy of a node tree (lists; atoms are immutable)."""
    if isinstance(n, list):
        return [deepcopy(x) for x in n]
    return n


_deepcopy = deepcopy


def new_uuid() -> str:
    return str(_uuid.uuid4())


def S(*parts: Any) -> list:
    """Build a node: S("at", 1.27, 2.54, 0) -> [Sym('at'), 1.27, 2.54, 0]. Nested lists pass through."""
    out: list = [Sym(parts[0])]
    for p in parts[1:]:
        out.append(p)
    return out


def prop(n: list, name: str) -> str | None:
    """Value of `(property "Name" "Value" ...)`."""
    for p in all_(n, "property"):
        if len(p) >= 3 and p[1] == name:
            return p[2]
    return None


def set_prop(n: list, name: str, value: str, hide: bool | None = None) -> list:
    for p in all_(n, "property"):
        if len(p) >= 3 and p[1] == name:
            p[2] = value
            if hide is not None:
                _set_hide(p, hide)
            return p
    p = S("property", name, value, S("at", 0, 0, 0), S("effects", S("font", S("size", 1.27, 1.27))))
    if hide:
        p.insert(4, S("hide", Sym("yes")))
    # insert after the last existing property to keep KiCad's ordering
    idx = 0
    for i, a in enumerate(n):
        if isinstance(a, list) and a and a[0] == "property":
            idx = i + 1
    n.insert(idx if idx else len(n), p)
    return p


def _set_hide(p: list, hide: bool) -> None:
    remove_children(p, "hide")
    if hide:
        # KiCad 10 places (hide yes) after (do_not_autoplace ..) / before (effects ..)
        eff = first(p, "effects")
        i = p.index(eff) if eff is not None else len(p)
        p.insert(i, S("hide", Sym("yes")))


def is_hidden(p: list) -> bool:
    """Is this property / text hidden? THE one reader -- do not re-derive it.

    KiCad writes the flag two ways and a reader that knows only one is silently wrong in the
    permissive direction. KiCad 9/10 put `(hide yes)` beside `(effects ..)`; KiCad 7 put a bare
    `hide` atom INSIDE effects. An audit of Stratos 2 that checked only inside effects reported
    488 metadata fields as drawn on the sheet when every one of them was hidden, and sent a
    diagnosis off after a problem that did not exist. Both forms, or neither.
    """
    h = first(p, "hide")
    if h is not None:
        a = atoms(h)
        return (str(a[0]) == "yes") if a else True
    eff = first(p, "effects")
    if eff is None:
        return False
    if any(str(v) == "hide" for v in atoms(eff)):
        return True
    h2 = first(eff, "hide")
    if h2 is not None:
        a = atoms(h2)
        return (str(a[0]) == "yes") if a else True
    return False


def at(n: list) -> tuple[float, float, float]:
    a = first(n, "at")
    if a is None:
        return (0.0, 0.0, 0.0)
    v = atoms(a)
    return (float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else 0.0)


def set_at(n: list, x: float, y: float, rot: float | None = None) -> None:
    a = first(n, "at")
    if a is None:
        n.append(S("at", x, y, *( [rot] if rot is not None else [])))
        return
    if rot is None:
        rot = at(n)[2]
    set_atoms(a, [x, y, rot] if rot or len(atoms(a)) > 2 else [x, y])


# --------------------------------------------------------------------------- typed wrappers


class Doc:
    def __init__(self, path: str | os.PathLike | None = None, root: list | None = None):
        self.path = Path(path) if path else None
        self.root = root if root is not None else (load(self.path) if self.path else None)

    def save(self, path: str | os.PathLike | None = None) -> Path:
        p = Path(path) if path else self.path
        if p is None:
            raise ValueError("no path")
        save(p, self.root)
        self.path = p
        return p

    @property
    def version(self) -> int | None:
        v = first(self.root, "version")
        return int(v[1]) if v else None


class SymLib(Doc):
    """`.kicad_sym` symbol library."""

    def names(self) -> list[str]:
        return [s[1] for s in all_(self.root, "symbol")]

    def symbol(self, name: str) -> list | None:
        for s in all_(self.root, "symbol"):
            if s[1] == name:
                return s
        return None

    @staticmethod
    def pins(sym: list) -> list[dict]:
        """Every pin of a library symbol across its units, in LIBRARY space (y-up, mm)."""
        out = []
        for unit in all_(sym, "symbol"):
            for p in all_(unit, "pin"):
                x, y, rot = at(p)
                out.append({
                    "number": _text(first(p, "number")),
                    "name": _text(first(p, "name")),
                    "type": str(p[1]), "shape": str(p[2]),
                    "x": x, "y": y, "rot": rot,
                    "length": float(first(p, "length")[1]) if first(p, "length") else 0.0,
                    "unit": unit[1],
                })
        return out

    @staticmethod
    def extends(sym: list) -> str | None:
        e = first(sym, "extends")
        return e[1] if e else None


def _text(n: list | None) -> str:
    return "" if n is None else str(n[1])


def _net_ref(net: list | None) -> tuple[int | None, str] | None:
    """(net "GND") [KiCad 10.0.6, name only] | (net 3 "GND") [older] | (net 3) -> (id|None, name)."""
    if not net:
        return None
    a = atoms(net)
    if len(a) == 1:
        return (None, a[0]) if isinstance(a[0], str) else (int(a[0]), "")
    return (int(a[0]) if isinstance(a[0], (int, float)) else None, str(a[-1]))


class Footprint(Doc):
    """`.kicad_mod` footprint (also usable on a `(footprint ...)` node inside a board)."""

    @property
    def name(self) -> str:
        return self.root[1]

    def pads(self) -> list[dict]:
        out = []
        for p in all_(self.root, "pad"):
            x, y, rot = at(p)
            size = first(p, "size")
            drill = first(p, "drill")
            layers = first(p, "layers")
            net = first(p, "net")
            out.append({
                "number": str(p[1]), "kind": str(p[2]), "shape": str(p[3]),
                "x": x, "y": y, "rot": rot,
                "w": float(size[1]) if size else 0.0, "h": float(size[2]) if size else 0.0,
                "drill": atoms(drill) if drill else None,
                "layers": [str(a) for a in atoms(layers)] if layers else [],
                "net": _net_ref(net),
                "node": p,
                # a custom pad's (size) is only its ANCHOR; the copper is the (primitives (gr_poly ...))
                # in pad-local mm, rotated with the pad (2026-09-17: the USB-C shell pads were 0.1 mm
                # dots to every gate, fanout drew a VBUS stub through one, Freerouting dropped a via on it)
                "primitives": [[(float(a[1]), float(a[2])) for a in all_(first(g, "pts"), "xy")]
                               for g in all_(first(p, "primitives"), "gr_poly")] if first(p, "primitives") is not None else [],
            })
        return out

    def layer_shapes(self, layer: str) -> list[list]:
        """fp_line/fp_rect/fp_circle/fp_arc/fp_poly nodes on one layer (e.g. F.CrtYd, F.Fab)."""
        out = []
        for k in children(self.root):
            if tag(k) in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"):
                l = first(k, "layer")
                if l and l[1] == layer:
                    out.append(k)
        return out

    def models(self) -> list[str]:
        return [m[1] for m in all_(self.root, "model")]

    @property
    def attr(self) -> list[str]:
        a = first(self.root, "attr")
        return [str(x) for x in atoms(a)] if a else []


class Sch(Doc):
    """`.kicad_sch` schematic sheet."""

    def lib_symbols(self) -> list:
        ls = first(self.root, "lib_symbols")
        if ls is None:
            ls = S("lib_symbols")
            # KiCad places lib_symbols after title_block/paper, before instances
            self.root.insert(_insert_index(self.root, after={"version", "generator", "generator_version", "uuid", "paper", "title_block"}), ls)
        return ls

    def symbols(self) -> list[list]:
        return all_(self.root, "symbol")

    def wires(self) -> list[list]:
        return all_(self.root, "wire")

    def labels(self) -> list[list]:
        return [k for k in children(self.root) if tag(k) in ("label", "global_label", "hierarchical_label")]

    def junctions(self) -> list[list]:
        return all_(self.root, "junction")

    def no_connects(self) -> list[list]:
        return all_(self.root, "no_connect")

    def sheets(self) -> list[list]:
        return all_(self.root, "sheet")


class Pcb(Doc):
    """`.kicad_pcb` board."""

    def footprints(self) -> list[list]:
        return all_(self.root, "footprint")

    def footprint(self, ref: str) -> list | None:
        for f in self.footprints():
            if prop(f, "Reference") == ref:
                return f
        return None

    def segments(self) -> list[list]:
        return all_(self.root, "segment")

    def arcs(self) -> list[list]:
        return all_(self.root, "arc")

    def vias(self) -> list[list]:
        return all_(self.root, "via")

    def zones(self) -> list[list]:
        return all_(self.root, "zone")

    def nets(self) -> dict[int, str]:
        return {int(n[1]): n[2] for n in all_(self.root, "net")}

    def net_id(self, name: str, create: bool = True) -> int:
        nets = self.nets()
        for i, nm in nets.items():
            if nm == name:
                return i
        if not create:
            raise KeyError(name)
        nid = max(nets) + 1 if nets else 1
        node = S("net", nid, name)
        # nets sit after (setup ...) and before footprints
        idx = _insert_index(self.root, after={"version", "generator", "generator_version", "general", "paper", "title_block", "layers", "setup", "property", "net"})
        self.root.insert(idx, node)
        return nid

    def layers(self) -> list[tuple[int, str, str]]:
        ls = first(self.root, "layers")
        return [(int(l[0]), str(l[1]), str(l[2])) for l in children(ls)] if ls else []

    def graphics(self, layer: str | None = None) -> list[list]:
        out = []
        for k in children(self.root):
            if tag(k) in ("gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly", "gr_text", "gr_curve"):
                if layer is None:
                    out.append(k)
                else:
                    l = first(k, "layer")
                    if l and l[1] == layer:
                        out.append(k)
        return out


def _insert_index(root: list, after: set[str]) -> int:
    idx = 1
    for i, a in enumerate(root):
        if isinstance(a, list) and a and a[0] in after:
            idx = i + 1
    return idx


# --------------------------------------------------------------------------- project json


def load_pro(path: str | os.PathLike) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_pro(path: str | os.PathLike, data: dict) -> None:
    p = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# --------------------------------------------------------------------------- cli


def _roundtrip(path: str) -> int:
    text = Path(path).read_text(encoding="utf-8")
    a = parse(text)
    out = dumps(a)
    b = parse(out)
    same = a == b
    # KiCad's own formatting vs ours, ignoring whitespace differences
    norm = lambda s: re.sub(r"\s+", " ", s).strip()
    ws_same = norm(text) == norm(out)
    print(f"{path}: parse->dumps->parse identical={same}; whitespace-normalised text identical={ws_same}; "
          f"{len(text)} -> {len(out)} bytes")
    return 0 if same else 1


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--roundtrip", nargs="+", metavar="FILE", help="prove parse->dumps->parse identity")
    ap.add_argument("--rewrite", nargs="+", metavar="FILE", help="re-save FILE through this writer (in place)")
    args = ap.parse_args()
    rc = 0
    for f in args.roundtrip or []:
        rc |= _roundtrip(f)
    for f in args.rewrite or []:
        save(f, load(f))
        print(f"rewrote {f}")
    sys.exit(rc)
