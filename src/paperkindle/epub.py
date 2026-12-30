"""Write a Paper as an EPUB 3 file."""

from __future__ import annotations

import datetime as dt
import uuid
import zipfile
from pathlib import Path

from lxml import etree

from .clean import MATHML, XHTML, Paper, local, text_of

CSS = """\
body { margin: 0; line-height: 1.35; }
h1 { font-size: 1.4em; text-align: center; margin: 0.5em 0; }
h2 { font-size: 1.2em; margin: 1.2em 0 0.4em; page-break-after: avoid; }
h3 { font-size: 1.08em; margin: 1em 0 0.3em; page-break-after: avoid; }
h4, h5, h6 { font-size: 1em; margin: 0.8em 0 0.2em; page-break-after: avoid; }
p { margin: 0 0 0.6em; }
.authors { text-align: center; font-size: 0.9em; }
.source { text-align: center; font-size: 0.8em; }
.abstract { margin: 0.8em 1em; font-size: 0.95em; }
.equation { margin: 0.7em 0; text-align: center; }
.eqno { font-size: 0.85em; }
figure { margin: 1em 0; text-align: center; }
figcaption, .caption { font-size: 0.85em; text-align: left; margin: 0.4em 0; }
img { max-width: 100%; }
.formula-image { margin: 0.6em 0; text-align: center; }
table.data { border-collapse: collapse; margin: 0.5em auto; font-size: 0.85em;
  border-top: 1px solid; border-bottom: 1px solid; }
table.wide { font-size: 0.7em; }
table.data th, table.data td { padding: 0.2em 0.4em; text-align: center;
  vertical-align: top; }
table.data th { font-weight: bold; }
table.data thead th { border-bottom: 1px solid; }
table.data .l { text-align: left; }
table.data .r { text-align: right; }
.footnote, .bibitem { font-size: 0.85em; }
.theorem, .proof { margin: 0.8em 0; }
pre { font-family: monospace; font-size: 0.8em; white-space: pre-wrap;
  text-align: left; }
.listing { font-size: 0.9em; text-align: left; }
.line { display: block; }
"""

MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".gif": "image/gif"}


def _ser(el) -> bytes:
    return etree.tostring(el, xml_declaration=True, encoding="utf-8",
                          doctype="<!DOCTYPE html>")


def _page(title: str, body) -> bytes:
    root = etree.Element(f"{{{XHTML}}}html", nsmap={None: XHTML})
    root.set("lang", "en")
    root.set("{http://www.w3.org/XML/1998/namespace}lang", "en")
    head = etree.SubElement(root, f"{{{XHTML}}}head")
    etree.SubElement(head, f"{{{XHTML}}}title").text = title
    link = etree.SubElement(head, f"{{{XHTML}}}link")
    link.set("rel", "stylesheet")
    link.set("type", "text/css")
    link.set("href", "style.css")
    root.append(body)
    return _ser(root)


def _toc(body):
    """Nested list of (level, id, text) from the headings, h2 and h3 only."""
    items = []
    for n, h in enumerate(body.iter(f"{{{XHTML}}}h2", f"{{{XHTML}}}h3")):
        label = text_of(h)
        if not label:
            continue
        if not h.get("id"):
            h.set("id", f"heading{n}")
        items.append((2 if local(h) == "h2" else 3, h.get("id"), label))
    return items


def _nav(title, items) -> bytes:
    X = f"{{{XHTML}}}"
    body = etree.Element(X + "body", nsmap={None: XHTML})
    nav = etree.SubElement(body, X + "nav")
    nav.set("{http://www.idpf.org/2007/ops}type", "toc")
    etree.SubElement(nav, X + "h1").text = "Contents"
    top = etree.SubElement(nav, X + "ol")
    last = None
    for level, ident, label in items or [(2, None, title)]:
        target = top
        if level == 3 and last is not None:
            subs = last.findall(X + "ol")
            target = subs[0] if subs else etree.SubElement(last, X + "ol")
        li = etree.SubElement(target, X + "li")
        a = etree.SubElement(li, X + "a")
        a.set("href", "paper.xhtml" + (f"#{ident}" if ident else ""))
        a.text = label
        if level == 2:
            last = li
    return _page(title, body)


def write_epub(paper: Paper, dest: Path) -> Path:
    body = paper.body
    items = _toc(body)
    has_math = next(body.iter(f"{{{MATHML}}}math"), None) is not None
    OPF, DC = "http://www.idpf.org/2007/opf", "http://purl.org/dc/elements/1.1/"
    pkg = etree.Element(f"{{{OPF}}}package", nsmap={None: OPF, "dc": DC})
    pkg.set("version", "3.0")
    pkg.set("unique-identifier", "id")
    meta = etree.SubElement(pkg, f"{{{OPF}}}metadata")
    ident = etree.SubElement(meta, f"{{{DC}}}identifier")
    ident.set("id", "id")
    ident.text = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, paper.source + paper.title))
    etree.SubElement(meta, f"{{{DC}}}title").text = paper.title
    etree.SubElement(meta, f"{{{DC}}}language").text = "en"
    for name in paper.authors:
        etree.SubElement(meta, f"{{{DC}}}creator").text = name
    mod = etree.SubElement(meta, f"{{{OPF}}}meta")
    mod.set("property", "dcterms:modified")
    mod.text = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest = etree.SubElement(pkg, f"{{{OPF}}}manifest")

    def item(ident, href, media, props=None):
        el = etree.SubElement(manifest, f"{{{OPF}}}item")
        el.set("id", ident)
        el.set("href", href)
        el.set("media-type", media)
        if props:
            el.set("properties", props)

    item("nav", "nav.xhtml", "application/xhtml+xml", "nav")
    item("paper", "paper.xhtml", "application/xhtml+xml", "mathml" if has_math else None)
    item("css", "style.css", "text/css")
    for i, name in enumerate(sorted(paper.images)):
        item(f"img{i}", f"images/{name}", MEDIA[Path(name).suffix.lower()])
    spine = etree.SubElement(pkg, f"{{{OPF}}}spine")
    etree.SubElement(spine, f"{{{OPF}}}itemref").set("idref", "paper")

    container = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container)
        z.writestr("OEBPS/content.opf",
                   etree.tostring(pkg, xml_declaration=True, encoding="utf-8",
                                  pretty_print=True))
        z.writestr("OEBPS/nav.xhtml", _nav(paper.title, items))
        z.writestr("OEBPS/paper.xhtml", _page(paper.title, body))
        z.writestr("OEBPS/style.css", CSS)
        for name, data in paper.images.items():
            z.writestr(f"OEBPS/images/{name}", data, zipfile.ZIP_STORED)
    tmp.replace(dest)
    return dest
