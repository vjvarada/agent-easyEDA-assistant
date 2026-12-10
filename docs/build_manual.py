"""Build the GitHub-readable and PDF copies of the beginner's manual.

    python docs/build_manual.py

GitHub shows an .html file as source code but renders Markdown, so this turns
pcb-design-manual.html (the one to edit) into pcb-design-manual.md and images/,
and prints it to pcb-design-manual.pdf. Never edit the .md or .pdf by hand.
Needs beautifulsoup4, and playwright with Chromium for the PDF.
"""
import base64
import pathlib
import re
import sys
import textwrap

from bs4 import BeautifulSoup, NavigableString

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "pcb-design-manual.html"
OUT = HERE / "pcb-design-manual.md"
PDF = HERE / "pcb-design-manual.pdf"
IMG = HERE / "images"
BOARD = "my-board"


def slug(text):
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def squash(text):
    return re.sub(r"\s+", " ", text)


class Builder:
    def __init__(self, soup):
        self.out = []
        self.anchor = {}          # html id -> GitHub heading anchor
        for el in soup.select("main [id]"):
            h = el if el.name in ("h2", "h3") else el.find("h3")
            if h and el.name in ("h2", "section"):
                self.anchor[el["id"]] = slug(self.heading(h))

    def heading(self, h):
        via = h.find_previous_sibling(class_="via")
        text = squash(h.get_text()).strip()
        return f"{via.get_text()}. {text}" if via else text

    # ---- inline -----------------------------------------------------------
    def inline(self, node):
        s = ""
        for c in node.children:
            if isinstance(c, NavigableString):
                s += squash(str(c)).replace("<", "&lt;").replace("*", r"\*")
            elif c.name in ("strong", "b"):
                s += f"**{self.inline(c).strip()}**"
            elif c.name == "em":
                s += f"*{self.inline(c).strip()}*"
            elif c.name == "code":
                s += f"`{squash(c.get_text())}`"
            elif c.name == "kbd":
                s += f"<kbd>{c.get_text()}</kbd>"
            elif c.name == "a":
                href = c["href"]
                if href.startswith("#"):
                    href = "#" + self.anchor[href[1:]]
                s += f"[{self.inline(c)}]({href})"
            elif c.name != "input":
                s += self.inline(c)
        return s

    # ---- blocks -----------------------------------------------------------
    def put(self, text, pad=""):
        lines = text.strip("\n").split("\n")
        self.out += [(pad + ln).rstrip() for ln in lines] + [""]

    def alert(self, kind, el, pad):
        # GitHub draws an alert box only at the top level; inside a list it must be a plain quote
        tag = "" if pad else f"> [!{kind}]\n"
        self.put(f"{tag}> {self.inline(el).strip()}", pad)

    def table(self, rows, pad):
        head, *body = rows
        md = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
        md += ["| " + " | ".join(r) + " |" for r in body]
        self.put("\n".join(md), pad)

    def list(self, el, pad, number):
        for i, li in enumerate(el.find_all("li", recursive=False), 1):
            mark = f"{i}. " if number else "- "
            if li.find(["h4", "ul", "ol", "p", "div"], recursive=False):
                self.put(f"{mark}**{self.inline(li.find('h4'))}**", pad)
                li.find("h4").extract()
                self.blocks(li, pad + " " * len(mark))
            elif "flow" in (el.get("class") or []):
                who, what = li.find_all("span", recursive=False)
                self.out.append(f"{pad}{mark}**{who.get_text()}:** {self.inline(what).strip()}")
            else:
                self.out.append(f"{pad}{mark}{self.inline(li).strip()}")
        self.out.append("")

    def figure(self, el, pad):
        IMG.mkdir(exist_ok=True)
        svg, img, cap = el.find("svg"), el.find("img"), el.find("figcaption")
        if svg:
            svg = BeautifulSoup(str(svg), "html.parser").svg
            svg["xmlns"] = "http://www.w3.org/2000/svg"
            alt = svg["aria-label"]
            text = re.sub(r"\bviewbox=", "viewBox=", str(svg))
            for low, real in (("refx", "refX"), ("refy", "refY"), ("markerwidth", "markerWidth"),
                              ("markerheight", "markerHeight")):
                text = re.sub(rf"\b{low}=", f"{real}=", text)
            # a solid sheet, so the drawing also reads on GitHub's dark theme
            text = re.sub(r"(<svg[^>]*>)", r'\1<rect width="100%" height="100%" fill="#fffdf4"/>', text, count=1)
            (IMG / "ten-steps.svg").write_text(text, encoding="utf-8", newline="\n")
            name = "ten-steps.svg"
        else:
            alt, name = img["alt"], "schematic-preview.png"
            (IMG / name).write_bytes(base64.b64decode(img["src"].split(",", 1)[1]))
        self.put(f"![{alt}](images/{name})", pad)
        if cap:
            self.put(f"*{self.inline(cap).strip()}*", pad)

    def blocks(self, parent, pad=""):
        for el in parent.children:
            if isinstance(el, NavigableString):
                if el.strip():
                    sys.exit(f"loose text the converter would lose: {el.strip()[:60]!r}")
                continue
            cls = el.get("class") or []
            if "name" in cls:
                self.put(f"The prompts below use `{BOARD}`. **Replace it with your board's name**, in lowercase "
                         "letters and hyphens, such as `fan-controller`.", pad)
            elif "say" in cls:
                self.put(f"**{el.b.get_text()}:**", pad)
                text = textwrap.fill(squash(el.p.get_text()).strip(), 84, break_on_hyphens=False,
                                     break_long_words=False)
                self.put(f"```text\n{text}\n```", pad)
            elif "done" in cls:
                self.put(f"**{el.h4.get_text()}**", pad)
                for lab in el.find_all("label"):
                    self.out.append(f"{pad}- [ ] {self.inline(lab).strip()}")
                self.out.append("")
            elif "help" in cls:
                self.alert("WARNING", el.p, pad)
            elif "real" in cls:
                self.alert("NOTE", el.p, pad)
            elif el.name == "h1":
                self.put(f"# {self.inline(el)}")
                self.put("> **Reading this on GitHub?** This page is the full manual. The copy with fill-in prompts and "
                         "saved checklists is `docs/pcb-design-manual.html` in the harness folder: double-click it "
                         "to open it in your browser.")
            elif el.name == "h2":
                self.put(f"## {self.heading(el)}")
            elif el.name == "h3":
                self.put(f"### {self.heading(el)}")
            elif el.name == "h4":
                self.put(f"#### {self.inline(el)}", pad)
            elif el.name == "p" and "stage" in cls:
                self.put(f"*{self.inline(el).strip()}*", pad)
            elif el.name in ("p", "footer"):
                self.put(self.inline(el).strip(), pad)
            elif el.name in ("ul", "ol"):
                self.list(el, pad, el.name == "ol")
            elif el.name == "table":
                cells = [[self.inline(c).replace(" ", " ").strip() for c in tr.find_all(["th", "td"])]
                         for tr in el.find_all("tr")]
                for r in cells[1:]:
                    r[0] = f"**{r[0]}**"
                self.table(cells, pad)
            elif el.name == "dl":
                pairs = zip(el.find_all("dt"), el.find_all("dd"))
                self.table([["Word", "Meaning"]] + [[f"**{self.inline(a)}**", self.inline(b)] for a, b in pairs], pad)
            elif el.name == "figure":
                self.figure(el, pad)
            elif el.name in ("div", "section", "header"):
                self.blocks(el, pad)
            elif el.name == "span" and "via" in cls:
                pass
            else:
                sys.exit(f"no rule for <{el.name} class={cls}>")


def build_pdf():
    from playwright.sync_api import sync_playwright
    foot = ('<div style="width:100%;font:8px Segoe UI,sans-serif;color:#566074;padding:0 16mm;'
            'display:flex;justify-content:space-between"><span>Design a PCB with the EasyEDA harness</span>'
            '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()          # a fresh profile: no board name, no ticked boxes
        page.goto(SRC.as_uri())
        page.pdf(path=str(PDF), prefer_css_page_size=True, print_background=True, outline=True, tagged=True,
                 display_header_footer=True, header_template="<span></span>", footer_template=foot)
        browser.close()
    print(f"wrote {PDF.name} ({PDF.stat().st_size // 1024} KB)")


def main():
    soup = BeautifulSoup(SRC.read_text(encoding="utf-8"), "html.parser")
    b = Builder(soup)
    toc = ["## Contents", ""]
    for h in soup.select("main h2, main .step h3"):
        text = b.heading(h)
        toc.append(f"{'  ' if h.name == 'h3' else ''}- [{text}](#{slug(text)})")
    b.blocks(soup.main)
    text = "\n".join(b.out)
    first = text.index("\n## ")
    text = text[:first] + "\n" + "\n".join(toc) + "\n" + text[first:]
    note = "<!-- Built from pcb-design-manual.html by build_manual.py. Edit the HTML, then run: python docs/build_manual.py -->\n\n"
    text = note + re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.name} ({len(text.split())} words) and {len(list(IMG.iterdir()))} images")
    build_pdf()


if __name__ == "__main__":
    main()
