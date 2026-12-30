"""Fetch a paper's HTML (made from its LaTeX source) from arXiv or ar5iv."""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse

from lxml import etree, html

from .clean import Paper, by_class, classes, clean_body, local, remove, text_of
from .images import rasterise_svg, restore_svg_case, to_kindle

ID = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
HOSTS = ("https://arxiv.org/html/", "https://ar5iv.labs.arxiv.org/html/")
UA = "Mozilla/5.0 (compatible; paperkindle/0.1)"
MAX_BYTES = 60_000_000


class NotAvailable(Exception):
    pass


def parse_id(text: str) -> str | None:
    """Read an arXiv ID from a bare ID or an arXiv URL."""
    text = text.strip()
    m = re.fullmatch(rf"(?:arxiv:)?({ID})", text, re.I)
    if m:
        return m.group(1)
    m = re.match(rf"https?://(?:www\.|export\.|ar5iv\.labs\.)?arxiv\.org/\w+/({ID})", text)
    return m.group(1) if m else None


def fetch(url: str) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise NotAvailable(f"{url} is too large")
                return data, r.geturl(), r.headers.get_content_type()
        except urllib.error.HTTPError as e:
            if e.code in {429, 503} and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise NotAvailable(f"{url}: HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 2:
                time.sleep(2)
                continue
            raise NotAvailable(f"{url}: {e}") from e
    raise NotAvailable(url)


def load(arxiv_id: str) -> Paper:
    problems = []
    for host in HOSTS:
        try:
            data, final, _ = fetch(host + arxiv_id)
        except NotAvailable as e:
            problems.append(str(e))
            continue
        tree = html.document_fromstring(data, parser=html.HTMLParser(encoding="utf-8"))
        docs = by_class(tree, "ltx_document")
        if docs and "/html/" in final and len(text_of(docs[0])) > 2000:
            return from_latexml(docs[0], final, arxiv_id)
        problems.append(f"{host + arxiv_id}: no full-text HTML")
    raise NotAvailable("; ".join(problems))


def _authors(doc) -> list[str]:
    names = []
    for person in by_class(doc, "ltx_personname"):
        person = etree.fromstring(etree.tostring(person, with_tail=False))
        for junk in (by_class(person, "ltx_note") + by_class(person, "ltx_author_notes")
                     + person.xpath(".//sup|.//math|.//*[local-name()='math']")):
            remove(junk)
        for br in person.xpath(".//br"):
            br.tail = "\n" + (br.tail or "")
        first = "".join(person.itertext()).strip().split("\n")[0]
        name = re.sub(r"[\s\d*†‡§¶,&]+$", "", re.sub(r"\s+", " ", first)).strip()
        if name and len(name) < 80 and "@" not in name:
            names.append(name)
    return list(dict.fromkeys(names))


def from_latexml(doc, base: str, arxiv_id: str, get=fetch) -> Paper:
    paper = Paper(source=f"https://arxiv.org/abs/{arxiv_id}")
    title = by_class(doc, "ltx_title_document")
    if title:
        t = title[0]
        for note in by_class(t, "ltx_note"):
            remove(note)
        paper.title = text_of(t) or paper.title
        remove(t)
    paper.authors = _authors(doc)
    for block in by_class(doc, "ltx_authors") + by_class(doc, "ltx_dates"):
        remove(block)
    for nav in by_class(doc, "ltx_TOC") + by_class(doc, "ltx_page_navbar"):
        remove(nav)
    for t in by_class(doc, "ltx_title_abstract"):
        t.tag = "h2"
    # Vector figures are embedded as <object data="x.svg">, bitmaps as <img>.
    for obj in list(doc.iter("object")):
        for kid in list(obj):
            obj.remove(kid)
        obj.tag, obj.text = "img", None
        obj.set("src", obj.get("data") or "")
    for img in list(doc.iter("img")):
        _image(img, base, paper, get)
    for svg in [e for e in doc.iter() if local(e) == "svg"]:
        _svg(svg, paper)

    head = etree.Element("div")
    etree.SubElement(head, "h1").text = paper.title
    if paper.authors:
        p = etree.SubElement(head, "p")
        p.set("class", "authors")
        p.text = ", ".join(paper.authors)
    p = etree.SubElement(head, "p")
    p.set("class", "source")
    a = etree.SubElement(p, "a")
    a.set("href", paper.source)
    a.text = f"arXiv:{arxiv_id}"
    for i, kid in enumerate(list(head)):
        doc.insert(i, kid)
    paper.body = clean_body(doc, paper.warnings)
    return paper


def _image(img, base, paper, get):
    src = img.get("src") or ""
    try:
        if src.startswith("data:"):
            import base64
            head, _, payload = src.partition(",")
            if ";base64" not in head:
                raise ValueError("unsupported data URI")
            data, kind = base64.b64decode(payload), head[5:].split(";")[0]
        else:
            url = urljoin(base, src)
            if not (urlparse(url).hostname or "").endswith("arxiv.org"):
                raise ValueError("image is hosted outside arXiv")
            data, _, kind = get(url)
        if "svg" in kind or src.endswith(".svg"):
            data = rasterise_svg(data.decode("utf-8", "replace"))
        elif data[:5] == b"%PDF-":
            from .pdf import render_first_page
            data = render_first_page(data)
        _place(img, data, img.get("alt") or "Figure", paper)
    except Exception as e:  # a lost figure must not lose the paper
        paper.warnings.append(f"figure could not be included ({src[:80]}): {e}")
        note = etree.Element("p")
        note.text = "[Figure unavailable]"
        note.tail = img.tail
        img.getparent().replace(img, note)


def _svg(svg, paper):
    if svg.getparent() is None:
        return
    # resvg ignores HTML inside foreignObject, so turn it into plain SVG text.
    had_html = False
    for fo in [e for e in svg.iter() if local(e).lower() == "foreignobject"]:
        label = _plain(fo)
        had_html = had_html or bool(label)
        new = etree.Element("text")
        new.text = label
        new.set("font-size", "12")
        # LaTeXML draws these in a flipped coordinate system and flips back.
        if fo.get("transform"):
            new.set("transform", fo.get("transform"))
        new.set("y", str(_num(fo.get("height"), 12) * 0.8))
        new.tail = fo.tail
        fo.getparent().replace(fo, new)
    markup = restore_svg_case(etree.tostring(svg, encoding="unicode", with_tail=False))
    if "xmlns=" not in markup[:markup.find(">")]:
        markup = markup.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
    img = etree.Element("img")
    img.tail = svg.tail
    try:
        _place(img, rasterise_svg(markup), "Diagram", paper)
        svg.getparent().replace(svg, img)
        if had_html:
            paper.warnings.append("a diagram has text labels that were redrawn in a "
                                  "simplified way; check it against the PDF")
    except Exception as e:
        paper.warnings.append(f"a diagram could not be drawn: {e}")
        note = etree.Element("p")
        note.text = "[Diagram unavailable]"
        note.tail = svg.tail
        svg.getparent().replace(svg, note)


def _plain(el) -> str:
    el = etree.fromstring(etree.tostring(el, with_tail=False))
    for ann in [e for e in el.iter() if local(e).startswith("annotation")]:
        remove(ann)
    return text_of(el)


def _num(val, default):
    m = re.match(r"[\d.]+", val or "")
    return float(m.group()) if m else default


def _place(img, data, alt, paper):
    data, ext = to_kindle(data)
    name = f"fig{len(paper.images) + 1}{ext}"
    paper.images[name] = data
    for key in list(img.attrib):
        del img.attrib[key]
    img.set("src", f"images/{name}")
    img.set("alt", alt if alt != "Refer to caption" else "Figure")
