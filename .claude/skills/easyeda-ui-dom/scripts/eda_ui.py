"""Read and drive the EasyEDA Pro UI through the bridge's DOM access.

The bridge's /execute runs INSIDE the Electron renderer, so `document`,
`window` and the whole DOM are reachable alongside `eda.*`. No CDP, no debug
port, no app restart.

  python eda_ui.py menus                     # top menu bar
  python eda_ui.py menu Tools                # open a menu, list its items
  python eda_ui.py labels                    # every visible short label + xy
  python eda_ui.py inputs                    # every input field, placeholder+value
  python eda_ui.py find "Footprint Manager"  # locate text
  python eda_ui.py click "Device Standardization"
  python eda_ui.py rows 1400                 # group labels into table rows below y

Import it for scripted flows:
    import eda_ui
    eda_ui.ex('const el=findText("Tools",120); clickEl(el); await sleep(500); ...')

READING is reliable. DRIVING is not always: EasyEDA is a React app and some
widgets ignore synthetic events. ALWAYS verify a click landed (re-read the DOM,
check a document value) before believing it, and never report a UI action as
done on the strength of the dispatch alone -- see "Verify, don't assume" below.
"""
import json
import sys
import urllib.request

BRIDGE = "http://localhost:49620/execute"

# Injected before every snippet; use these helpers in your own code.
HELPERS = r"""
const sleep = ms => new Promise(r=>setTimeout(r,ms));
function fire(el, type){
  const r = el.getBoundingClientRect();
  const o = {bubbles:true, cancelable:true, view:window,
             clientX:r.x+r.width/2, clientY:r.y+r.height/2, button:0};
  try{ el.dispatchEvent(new PointerEvent(type, Object.assign({pointerId:1,
       pointerType:'mouse', isPrimary:true}, o))); }catch(e){}
  try{ el.dispatchEvent(new MouseEvent(type, o)); }catch(e){}
}
function clickEl(el){
  ['pointerover','pointerenter','mouseover','mouseenter','pointerdown',
   'mousedown','pointerup','mouseup','click'].forEach(t=>fire(el,t));
}
// React controlled inputs ignore `el.value = x`; go through the native setter.
function setInput(el, value){
  const setter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype, 'value').set;
  el.focus(); setter.call(el, value);
  el.dispatchEvent(new Event('input',{bubbles:true}));
  el.dispatchEvent(new Event('change',{bubbles:true}));
}
function key(el, k, code){
  ['keydown','keypress','keyup'].forEach(t=>el.dispatchEvent(
      new KeyboardEvent(t,{key:k, keyCode:code, which:code, bubbles:true})));
}
function findText(t, maxTop){
  let best=null;
  document.querySelectorAll('*').forEach(el=>{
    if(el.children.length) return;
    if((el.textContent||'').trim()!==t) return;
    const r=el.getBoundingClientRect();
    if(r.width<1||r.height<1) return;
    if(maxTop!==undefined && r.top>maxTop) return;
    if(!best) best=el;
  });
  return best;
}
function visibleLabels(minTop, maxTop){
  const seen=new Set(), out=[];
  document.querySelectorAll('*').forEach(el=>{
    if(el.children.length) return;
    const t=(el.textContent||'').trim();
    if(!t || t.length>80) return;
    const r=el.getBoundingClientRect();
    if(r.width<1||r.height<1) return;
    if(minTop!==undefined && r.top<minTop) return;
    if(maxTop!==undefined && r.top>maxTop) return;
    const k=t+'@'+Math.round(r.x)+','+Math.round(r.y);
    if(seen.has(k)) return; seen.add(k);
    out.push([t, Math.round(r.x+r.width/2), Math.round(r.y+r.height/2)]);
  });
  return out;
}
// Group labels into table rows -- the only sane way to read EasyEDA's grids.
function tableRows(minTop, minX, maxX, tol){
  tol = tol || 8;
  const rows={};
  visibleLabels(minTop).forEach(([t,x,y])=>{
    if(minX!==undefined && x<minX) return;
    if(maxX!==undefined && x>maxX) return;
    const k=Math.round(y/tol)*tol;
    (rows[k]=rows[k]||[]).push([t,x]);
  });
  return Object.keys(rows).sort((a,b)=>a-b).map(k=>
      [Number(k), rows[k].sort((a,b)=>a[1]-b[1]).map(c=>c[0]).join(' | ')]);
}
function closeOverlay(){
  const x=document.querySelector('div[class*=header_right_close]');
  if(x){ clickEl(x); return 'closed'; }
  document.dispatchEvent(new KeyboardEvent('keydown',
      {key:'Escape',keyCode:27,which:27,bubbles:true}));
  return 'escape';
}
"""


def ex(code, timeout=90):
    """Run JS in the renderer with HELPERS in scope. Body is an async context."""
    req = urllib.request.Request(
        BRIDGE, data=json.dumps({"code": HELPERS + code}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"success": False, "error": str(e)[:200]}


def j(code, timeout=90):
    d = ex(code, timeout)
    if not d.get("success"):
        raise SystemExit("bridge error: %s" % d.get("error"))
    try:
        return json.loads(d["result"])
    except (TypeError, ValueError):
        return d["result"]


TOP_MENUS = ["File", "Edit", "View", "Place", "Design", "Route", "Layout",
             "Tools", "Export", "Order", "Settings", "Help"]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd, arg = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)

    if cmd == "menus":
        r = j("return JSON.stringify(visibleLabels(0,120).filter(x=>%s.includes(x[0])));"
              % json.dumps(TOP_MENUS))
        for t, x, y in r:
            print("  %-10s (%s,%s)" % (t, x, y))

    elif cmd == "menu":
        r = j("""
          const el=findText(%s,120);
          if(!el) return JSON.stringify({err:'not found'});
          clickEl(el.parentElement||el); await sleep(700);
          const items=visibleLabels(30,700).filter(x=>x[0].length>2&&x[1]>300&&x[1]<1300);
          return JSON.stringify({items:items});
        """ % json.dumps(arg))
        if r.get("err"):
            print("  ", r["err"])
        else:
            for t, x, y in r["items"]:
                print("  %-46s (%s,%s)" % (t[:46], x, y))
        ex("return closeOverlay();")

    elif cmd == "labels":
        for t, x, y in j("return JSON.stringify(visibleLabels());"):
            if len(t) > 1:
                print("  %-50s (%s,%s)" % (t[:50], x, y))

    elif cmd == "inputs":
        r = j("""
          const out=[];
          document.querySelectorAll('input,textarea').forEach(el=>{
            const r=el.getBoundingClientRect(); if(r.width<20) return;
            out.push([el.placeholder||'', el.value||'', Math.round(r.x), Math.round(r.y)]);
          });
          return JSON.stringify(out);
        """)
        for p, v, x, y in r:
            print("  %-32s | %-30s (%s,%s)" % (p[:32], v[:30], x, y))

    elif cmd == "find":
        r = j("""
          const el=findText(%s);
          if(!el) return JSON.stringify({found:false});
          const r=el.getBoundingClientRect();
          return JSON.stringify({found:true, x:Math.round(r.x+r.width/2),
                                 y:Math.round(r.y+r.height/2), tag:el.tagName,
                                 cls:(el.className||'').toString().slice(0,60)});
        """ % json.dumps(arg))
        print(" ", r)

    elif cmd == "click":
        r = j("""
          const el=findText(%s);
          if(!el) return JSON.stringify({err:'not found'});
          const before=visibleLabels().length;
          clickEl(el.parentElement||el); await sleep(1200);
          return JSON.stringify({before:before, after:visibleLabels().length});
        """ % json.dumps(arg))
        print("  labels before=%s after=%s%s"
              % (r.get("before"), r.get("after"),
                 "   (no change - click may NOT have landed)"
                 if r.get("before") == r.get("after") else ""))

    elif cmd == "rows":
        for y, txt in j("return JSON.stringify(tableRows(%s));" % (arg or 0)):
            print("  y=%-6s %s" % (y, txt[:160]))

    elif cmd == "close":
        print(" ", j("return closeOverlay();"))

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
