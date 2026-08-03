"""Select or bulk-edit PCB component attributes (designators, names, ...) in EasyEDA Pro.

Works on both v2 and v3 by auto-detecting which enumeration route is alive:

  v3  pcb_PrimitiveAttribute.getAllPrimitiveId()  works       -> use the API
  v2  ...same call HANGS FOREVER                              -> parse getDocumentSource()

Examples
--------
  # what would be touched (always dry by default)
  python pcb_attr.py
  python pcb_attr.py --match '^[RC]\\d+$'
  python pcb_attr.py --key Name --include-hidden

  # select them in the editor so the user can edit via the properties panel
  python pcb_attr.py --match '^[RC]\\d+$' --select

  # or write the values directly
  python pcb_attr.py --match '^[RC]\\d+$' --set fontSize=20 --set lineWidth=6

Notes
-----
* Sizes are MIL. JLCPCB silkscreen minimum line width is 0.15 mm = 5.9 mil,
  so --set lineWidth=6 is the practical floor.
* pcb_SelectControl.doSelectPrimitives is BETA.
* A selection is dropped as soon as the user clicks the canvas; just re-run.
"""
import argparse
import json
import re
import sys
import urllib.request

BRIDGE = "http://localhost:49620/execute"

# --- v2 ATTR positional layout, verified against a real 2.2.47.7 document -----
# ["ATTR", id, ?, parentId, layer, x, y, key, value, keyVis, valueVis,
#  fontFamily, fontSize, ?, ?, ?, lineWidth, rotation, ...]
# Indices 2, 13, 14 and 15 are not identified; we never write them.
V2 = dict(id=1, parent=3, layer=4, x=5, y=6, key=7, value=8, keyVisible=9,
          valueVisible=10, fontFamily=11, fontSize=12, lineWidth=16, rotation=17)

FIELDS = ("id", "parent", "layer", "x", "y", "key", "value",
          "keyVisible", "valueVisible", "fontFamily", "fontSize", "lineWidth")


def ex(code, timeout=120):
    req = urllib.request.Request(
        BRIDGE, data=json.dumps({"code": code}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"success": False, "error": str(e)[:200]}


# ---------------------------------------------------------------- enumeration
API_READ = """
const ids=await eda.pcb_PrimitiveAttribute.getAllPrimitiveId();
const out=[];
for(const id of ids){
  const a=await eda.pcb_PrimitiveAttribute.get(id); if(!a) continue;
  out.push({id:id, parent:a.componentPrimitiveId||null, layer:a.layer, x:a.x, y:a.y,
            key:a.key, value:a.value, keyVisible:!!a.keyVisible,
            valueVisible:!!a.valueVisible, fontFamily:a.fontFamily,
            fontSize:a.fontSize, lineWidth:a.lineWidth});
}
return JSON.stringify(out);
"""


def via_api(probe_timeout):
    """v3 route. Returns None if the call hangs (v2) or is missing."""
    d = ex("const a=await eda.pcb_PrimitiveAttribute.getAllPrimitiveId();"
           "return 'n='+a.length;", timeout=probe_timeout)
    if not d.get("success"):
        return None
    d = ex(API_READ, timeout=300)
    if not d.get("success"):
        return None
    return json.loads(d["result"])


def via_source():
    """v2 route: read the saved document text and decode the ATTR records."""
    d = ex("const s=await eda.sys_FileManager.getDocumentSource(); return s;")
    if not d.get("success"):
        raise SystemExit("getDocumentSource failed: %s" % d.get("error"))
    out = []
    for ln in d["result"].splitlines():
        ln = ln.strip()
        if not ln.startswith('["ATTR"'):
            continue
        try:
            r = json.loads(ln)
        except Exception:
            continue
        rec = {}
        for f, i in V2.items():
            rec[f] = r[i] if i < len(r) else None
        rec["keyVisible"] = bool(rec["keyVisible"])
        rec["valueVisible"] = bool(rec["valueVisible"])
        out.append(rec)
    return out


def load(probe_timeout):
    rows = via_api(probe_timeout)
    if rows is not None:
        return rows, "API (pcb_PrimitiveAttribute)"
    return via_source(), "document source (v2 fallback - enumeration API hangs)"


# --------------------------------------------------------------------- action
MOD = """
const list=%s, patch=%s; let ok=0, fail=[];
for(const id of list){
  try{ await eda.pcb_PrimitiveAttribute.modify(id, patch); ok++; }
  catch(e){ fail.push(id+':'+e.message); }
}
return JSON.stringify({ok:ok,fail:fail});
"""


WHERE = re.compile(r"^\s*(\w+)\s*(<=|>=|==|!=|<|>)\s*(.+?)\s*$")
OPS = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}


def parse_where(expr):
    m = WHERE.match(expr)
    if not m:
        raise SystemExit("bad --where %r (want e.g. 'lineWidth<6')" % expr)
    field, op, raw = m.group(1), m.group(2), m.group(3)
    if field not in FIELDS:
        raise SystemExit("--where: unknown field %r, pick from %s"
                         % (field, ", ".join(FIELDS)))
    return field, op, coerce(raw)


def test_where(rec, field, op, want):
    got = rec.get(field)
    if got is None:
        return False
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        try:
            got = float(got)
        except (TypeError, ValueError):
            return False
        want = float(want)
    elif isinstance(want, str):
        got = str(got)
    return OPS[op](got, want)


def coerce(v):
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        f = float(v)
        return int(f) if f.is_integer() else f
    except ValueError:
        return v


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--key", default="Designator",
                   help="attribute key to filter on, or ALL (default: Designator)")
    p.add_argument("--match", default=None,
                   help=r"regex the attribute VALUE must match, e.g. '^[RC]\d+$'")
    p.add_argument("--layer", type=int, default=None, help="restrict to one layer id")
    p.add_argument("--include-hidden", action="store_true",
                   help="also match attributes that are not drawn on silkscreen")
    p.add_argument("--where", action="append", default=[], metavar="EXPR",
                   help="numeric/string test on a field, repeatable: 'lineWidth<6'")
    p.add_argument("--select", action="store_true",
                   help="select the matches in the editor")
    p.add_argument("--set", action="append", default=[], metavar="K=V",
                   help="property to write, repeatable (fontSize=20 lineWidth=6)")
    p.add_argument("--no-save", action="store_true", help="skip pcb_Document.save()")
    p.add_argument("--probe-timeout", type=int, default=12,
                   help="seconds to wait on the v3 enumeration API before falling back")
    a = p.parse_args()

    rows, route = load(a.probe_timeout)
    print("route: %s" % route)
    print("attributes read: %d" % len(rows))

    sel = rows
    if a.key != "ALL":
        sel = [r for r in sel if r["key"] == a.key]
    if not a.include_hidden:
        sel = [r for r in sel if r["keyVisible"] or r["valueVisible"]]
    if a.layer is not None:
        sel = [r for r in sel if r["layer"] == a.layer]
    for expr in a.where:
        f, op, want = parse_where(expr)
        before = len(sel)
        sel = [r for r in sel if test_where(r, f, op, want)]
        print("where %-18s -> %d (dropped %d)" % (expr, len(sel), before - len(sel)))
    spared = list(sel)
    if a.match:
        rx = re.compile(a.match)
        sel = [r for r in sel if rx.match(str(r["value"] or ""))]
        spared = [r for r in spared if not rx.match(str(r["value"] or ""))]
    else:
        spared = []

    print("matched: %d   (spared by --match: %d)" % (len(sel), len(spared)))
    if not sel:
        raise SystemExit("nothing matched")

    layers = {}
    for r in sel:
        layers[r["layer"]] = layers.get(r["layer"], 0) + 1
    print("layers: %s" % dict(sorted(layers.items())))

    styles = {}
    for r in sel:
        k = (r["fontFamily"], r["fontSize"], r["lineWidth"])
        styles[k] = styles.get(k, 0) + 1
    print("current styles (font, size, lineWidth):")
    for k, n in sorted(styles.items(), key=lambda kv: -kv[1]):
        print("  %-10s size %-9s lw %-5s  x%d" % (k[0], k[1], k[2], n))
    thin = sum(n for k, n in styles.items()
               if isinstance(k[2], (int, float)) and k[2] < 6)
    if thin:
        print("  !! %d below JLCPCB 6 mil silkscreen minimum - will print broken" % thin)

    print("sample: %s" % ", ".join("%s=%s" % (r["value"], r["id"]) for r in sel[:6]))
    ids = [r["id"] for r in sel]

    if not a.select and not a.set:
        raise SystemExit("\nDRY RUN - add --select and/or --set K=V")

    if a.select:
        print("\nselecting...")
        print("  clearSelected:", ex("return JSON.stringify("
                                     "await eda.pcb_SelectControl.clearSelected());").get("result"))
        r = ex("return JSON.stringify(await eda.pcb_SelectControl"
               ".doSelectPrimitives(%s));" % json.dumps(ids), timeout=180)
        print("  doSelectPrimitives:",
              r.get("result") if r.get("success") else "ERR %s" % r.get("error"))
        v = ex("const s=await eda.pcb_SelectControl.getAllSelectedPrimitives_PrimitiveId();"
               "return JSON.stringify(s.length);")
        print("  VERIFY selected: %s   expected: %d" % (v.get("result"), len(ids)))

    if a.set:
        patch = dict(kv.split("=", 1) for kv in a.set)
        patch = {k: coerce(v) for k, v in patch.items()}
        print("\nwriting %s to %d attributes..." % (patch, len(ids)))
        done = 0
        for i in range(0, len(ids), 25):
            r = ex(MOD % (json.dumps(ids[i:i + 25]), json.dumps(patch)))
            if not r.get("success"):
                print("  batch %d ERROR %s" % (i, r.get("error")))
                continue
            res = json.loads(r["result"])
            done += res["ok"]
            if res["fail"]:
                print("  fail:", res["fail"][:3])
        print("  applied %d/%d" % (done, len(ids)))

        after, _ = load(a.probe_timeout)
        idx = {r["id"]: r for r in after}
        bad = [i for i in ids if i in idx
               and any(idx[i].get(k) != v for k, v in patch.items())]
        print("  VERIFY off-target: %d %s" % (len(bad), bad[:5]))
        if not a.no_save:
            print("  SAVE:", ex("return JSON.stringify("
                                "await eda.pcb_Document.save());").get("result"))


if __name__ == "__main__":
    sys.exit(main())
