"""Compact lookup over the easyeda-api skill's reference docs.

The reference tree is ~2.5 MB across 297 markdown files, and every method's
parameters are rendered as a multi-line HTML <table>. Reading a class doc to
recover one signature costs 3k-13k tokens; this returns the same facts in a
few hundred.

    edaapi.py pcb_PrimitiveLine.create   one method: signature, params, returns
    edaapi.py PCB_PrimitiveLine          class outline: every method, one line
    edaapi.py -s "net class"             search method names + signatures
    edaapi.py -e EPCB_LayerId            enum members
    edaapi.py -i IPCB_PrimitiveLine      interface properties

Names are matched case-insensitively and an `eda.` prefix is ignored, so
`eda.pcb_PrimitiveLine.create` and `PCB_PRIMITIVELINE.CREATE` both work.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

REFS = Path(
    os.environ.get(
        "EDA_API_REFS",
        Path.home() / ".claude" / "skills" / "easyeda-api" / "references",
    )
)

BETA_NOTE = "This API is provided as a beta preview"


def _die(msg: str) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def _unescape(s: str) -> str:
    """Strip the doc generator's markdown escaping and link syntax."""
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)  # generator's <!-- --> spacers
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)  # [Name](../x.md) -> Name
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    s = s.replace("\\_", "_").replace("\\|", "|").replace("\\<", "<")
    return s.replace("`", "").strip()


def _find(kinds: str | tuple[str, ...], name: str) -> Path:
    """Locate a doc by stem. The generator files I*/T* under classes/ and
    types/ rather than interfaces/, so callers pass every plausible dir."""
    if isinstance(kinds, str):
        kinds = (kinds,)
    dirs = [REFS / k for k in kinds if (REFS / k).is_dir()]
    if not dirs:
        _die(f"reference dir not found under {REFS}\n"
             "Set EDA_API_REFS to the references/ path.")
    want = name.lower()
    files = [p for d in dirs for p in d.glob("*.md")]
    for p in files:
        if p.stem.lower() == want:
            return p
    near = sorted({p.stem: p for p in files if want in p.stem.lower()}.items())
    if len(near) == 1:
        return near[0][1]
    if near:
        _die(f"'{name}' is ambiguous:\n  " + "\n  ".join(s for s, _ in near[:20]))
    _die(f"nothing named '{name}' in {'/, '.join(kinds)}/. "
         f"Try: edaapi.py -s {name}")


# --- HTML parameter tables -------------------------------------------------
# Cells are separated by </td><td> with blank lines around the content, so we
# split on the tags and take whatever text survives.

def _cells(row_html: str) -> list[str]:
    parts = re.split(r"</td>\s*<td>", row_html)
    return [_unescape(re.sub(r"<[^>]+>", " ", p)) for p in parts]


def _param_rows(section: str) -> list[tuple[str, str, str]]:
    m = re.search(r"## Parameters(.*?)(?=\n## |\Z)", section, re.S)
    if not m:
        return []
    body = m.group(1)
    rows = []
    for raw in re.split(r"</tr>", body):
        if "<th>" in raw or "</td>" not in raw:
            continue
        c = _cells(raw)
        if len(c) >= 2 and c[0]:
            desc = c[2] if len(c) > 2 else ""
            rows.append((c[0], c[1], " ".join(desc.split())))
    return rows


def _returns(section: str) -> str:
    m = re.search(r"## Returns\s*(.*?)(?=\n### |\n## |\Z)", section, re.S)
    if not m:
        return ""
    lines = [_unescape(ln) for ln in m.group(1).strip().splitlines() if ln.strip()]
    return " — ".join(ln for ln in lines if ln)


def _signature(section: str) -> str:
    m = re.search(r"## Signature\s*```typescript\s*(.*?)```", section, re.S)
    return _unescape(m.group(1)) if m else ""


def _summary(section: str) -> str:
    """The one-line description sitting between the H1 and '## Signature'."""
    m = re.search(r"^# .*?\n(.*?)(?=\n## )", section, re.S | re.M)
    if not m:
        return ""
    for line in m.group(1).strip().splitlines():
        line = line.strip()
        if line and not line.startswith(">"):
            return _unescape(line)
    return ""


def _split_methods(text: str) -> dict[str, str]:
    """Map the '### methodname' anchors to their section bodies."""
    detail = re.split(r"\n## (?:方法详情|Method Details)\s*\n", text, maxsplit=1)
    body = detail[1] if len(detail) > 1 else text
    out: dict[str, str] = {}
    parts = re.split(r"\n### (\S+)\s*\n", "\n" + body)
    for i in range(1, len(parts) - 1, 2):
        out[parts[i].strip()] = parts[i + 1]
    return out


# --- output modes ----------------------------------------------------------

def show_method(cls: str, meth: str) -> None:
    path = _find("classes", cls)
    text = path.read_text(encoding="utf-8")
    methods = _split_methods(text)

    want = meth.lower()
    # Overloads are stored as `get`, `get_1`, `get_2`; show every one.
    keys = [k for k in methods if k.lower() == want or k.lower().startswith(want + "_")]
    if not keys:
        avail = ", ".join(sorted({k.split("_")[0] for k in methods}))
        _die(f"{path.stem} has no method '{meth}'.\nHas: {avail}")

    print(f"# {path.stem}.{meth}")
    for k in sorted(keys):
        sec = methods[k]
        if BETA_NOTE in sec:
            print("BETA — may change; do not rely on it in production.")
        sig = _signature(sec)
        if len(keys) > 1:
            print(f"\n--- overload {k} ---")
        summ = _summary(sec)
        if summ:
            print(summ)
        print(sig)
        params = _param_rows(sec)
        if params:
            for pname, ptype, pdesc in params:
                opt = ""
                if "_(Optional)_" in pdesc:
                    pdesc = pdesc.replace("_(Optional)_", "").strip()
                    opt = " (optional)"
                tail = f" — {pdesc}" if pdesc else ""
                print(f"  {pname}: {ptype}{opt}{tail}")
        ret = _returns(sec)
        if ret:
            print(f"  -> {ret}")


def show_class(cls: str) -> None:
    """One line per method, pulled from _quick-reference.md (already compact)."""
    path = _find("classes", cls)
    qr = REFS / "_quick-reference.md"
    if qr.is_file():
        text = qr.read_text(encoding="utf-8")
        m = re.search(
            rf"\n## {re.escape(path.stem)}\s*\n(.*?)(?=\n## |\Z)", text, re.S
        )
        if m:
            print(f"# {path.stem}")
            for line in m.group(1).strip().splitlines():
                line = line.strip()
                if line.startswith("- **"):
                    sig = re.sub(r"^- \*\*[^*]+\*\*: ", "  ", line)
                    print(_unescape(sig).replace("`", ""))
                elif line and not line.startswith(("```", "declare", "---")):
                    print(_unescape(line))
            print(f"\n(detail: edaapi.py {path.stem}.<method>)")
            return
    # Fall back to the class doc's own method anchors.
    methods = _split_methods(path.read_text(encoding="utf-8"))
    print(f"# {path.stem}")
    for k in sorted(methods):
        print("  " + _signature(methods[k]))


def show_enum(name: str) -> None:
    path = _find(("enums", "types"), name)
    text = path.read_text(encoding="utf-8")
    print(f"# {path.stem}")
    summ = _summary(text)
    if summ:
        print(summ)
    seen = set()
    for raw in re.split(r"</tr>", text):
        if "<th>" in raw or "</td>" not in raw:
            continue
        c = _cells(raw)
        if len(c) >= 2 and c[0] and c[0] not in seen:
            seen.add(c[0])
            desc = " ".join(c[2].split()) if len(c) > 2 else ""
            print(f"  {c[0]} = {c[1]}" + (f" — {desc}" if desc else ""))
    if not seen:
        for line in text.splitlines():
            if "=" in line and not line.startswith(("#", ">", "|")):
                print("  " + _unescape(line))


def show_interface(name: str) -> None:
    path = _find(("interfaces", "classes", "types"), name)
    text = path.read_text(encoding="utf-8")
    print(f"# {path.stem}")
    summ = _summary(text)
    if summ:
        print(summ)
    seen = set()
    for raw in re.split(r"</tr>", text):
        if "<th>" in raw or "</td>" not in raw:
            continue
        c = _cells(raw)
        if len(c) >= 2 and c[0] and c[0] not in seen:
            seen.add(c[0])
            # Columns are Property | Modifiers | Type | Description.
            rest = [x for x in c[1:] if x]
            typ = rest[-2] if len(rest) >= 2 else (rest[0] if rest else "")
            desc = " ".join(rest[-1].split()) if len(rest) >= 2 else ""
            print(f"  {c[0]}: {typ}" + (f" — {desc}" if desc else ""))


def search(term: str, limit: int) -> None:
    """Scan _quick-reference.md so hits come back as signatures, not prose."""
    qr = REFS / "_quick-reference.md"
    if not qr.is_file():
        _die(f"missing {qr}")
    pat = re.compile(re.escape(term), re.I)
    cls = ""
    hits = 0
    for line in qr.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            cls = line[3:].strip()
        elif line.startswith("- **") and pat.search(line):
            sig = _unescape(re.sub(r"^- \*\*[^*]+\*\*: ", "", line)).replace("`", "")
            print(f"{cls}.{sig}")
            hits += 1
            if hits >= limit:
                print(f"... (stopped at {limit}; narrow the term)")
                return
    if not hits:
        # Second pass: class names and descriptions.
        for line in qr.read_text(encoding="utf-8").splitlines():
            if line.startswith("## ") and pat.search(line):
                print(f"class {line[3:].strip()}")
                hits += 1
    if not hits:
        print(f"no match for '{term}'")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Compact EasyEDA Pro API lookup.",
        epilog="Class/method names are case-insensitive; a leading 'eda.' is ignored.",
    )
    ap.add_argument("target", nargs="?", help="Class or Class.method")
    ap.add_argument("-s", "--search", metavar="TERM", help="search method signatures")
    ap.add_argument("-e", "--enum", metavar="NAME", help="show an enum's members")
    ap.add_argument("-i", "--interface", metavar="NAME", help="show interface properties")
    ap.add_argument("-n", "--limit", type=int, default=40, help="max search hits")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.search:
        return search(args.search, args.limit)
    if args.enum:
        return show_enum(args.enum)
    if args.interface:
        return show_interface(args.interface)
    if not args.target:
        ap.print_help()
        raise SystemExit(2)

    t = args.target
    if t.lower().startswith("eda."):
        t = t[4:]
    if "." in t:
        cls, meth = t.split(".", 1)
        return show_method(cls, meth.rstrip("()"))
    show_class(t)


if __name__ == "__main__":
    main()
