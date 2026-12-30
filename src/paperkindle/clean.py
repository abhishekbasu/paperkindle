"""Turn LaTeXML-style HTML into the small XHTML subset Kindle renders reliably.

Every source (arXiv HTML or parsed PDF) goes through this module, so the rules
about what a Kindle can and cannot display live in one place.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from lxml import etree, html

XHTML = "http://www.w3.org/1999/xhtml"
MATHML = "http://www.w3.org/1998/Math/MathML"

# Elements Amazon lists as supported by Enhanced Typesetting (KDP "Text
# Guidelines - Reflowable"). `annotation` is omitted: we drop the TeX source.
MATH_OK = set(
    "math mrow mi mn mo ms mtext mspace mfrac msqrt mroot mstyle mpadded mphantom "
    "mfenced menclose msub msup msubsup munder mover munderover mmultiscripts "
    "mprescripts none mtable mtr mtd mlabeledtr maligngroup malignmark".split()
)
MATH_ATTRS = set(
    "display mathvariant stretchy fence separator lspace rspace minsize maxsize "
    "movablelimits accent accentunder linethickness columnalign rowalign "
    "columnspan rowspan width height depth voffset displaystyle scriptlevel "
    "columnspacing rowspacing columnlines rowlines notation open close "
    "separators largeop symmetric".split()
)
SAFE_NOTATIONS = {"box", "top", "bottom", "left", "right", "horizontalstrike",
                  "updiagonalstrike", "downdiagonalstrike", "verticalstrike",
                  "roundedbox", "circle"}

BLOCK = set(
    "p div section figure figcaption table ul ol li dl dt dd blockquote pre "
    "h1 h2 h3 h4 h5 h6 hr aside".split()
)
KEEP = BLOCK | set(
    "a em strong b i u s sub sup span code br img cite q small caption thead "
    "tbody tfoot tr th td".split()
)
DROP = set("script style link meta button nav header footer form dialog noscript "
           "object iframe input label template".split())
ATTRS = {
    "a": {"href"}, "img": {"src", "alt", "style"},
    "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"},
}

MAX_CELLS = 1800
MAX_CHARS = 20000


@dataclass
class Paper:
    title: str = "Untitled paper"
    authors: list[str] = field(default_factory=list)
    body: etree._Element | None = None
    # name -> bytes, referenced from the body as images/<name>
    images: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    source: str = ""


def classes(el) -> set[str]:
    return set((el.get("class") or "").split())


def local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def text_of(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip()


def by_class(root, name: str) -> list:
    return root.xpath(
        f'.//*[contains(concat(" ", normalize-space(@class), " "), " {name} ")]'
    )


def remove(el) -> None:
    """Delete an element but keep the text that follows it."""
    parent = el.getparent()
    if parent is None:
        return
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def unwrap(el) -> None:
    """Replace an element with its own contents."""
    parent = el.getparent()
    idx = parent.index(el)
    prev = el.getprevious()
    if el.text:
        if prev is not None:
            prev.tail = (prev.tail or "") + el.text
        else:
            parent.text = (parent.text or "") + el.text
    kids = list(el)
    for i, kid in enumerate(kids):
        parent.insert(idx + i, kid)
    if el.tail:
        if kids:
            kids[-1].tail = (kids[-1].tail or "") + el.tail
        elif prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


# ---------------------------------------------------------------- math

def clean_math(math) -> etree._Element:
    """Rebuild a <math> element with only supported tags and attributes."""

    def build(node):
        tag = local(node).lower()
        if tag in {"annotation", "annotation-xml", ""}:
            return []
        if tag == "semantics":
            for kid in node:  # presentation child comes first
                if local(kid).lower() not in {"annotation", "annotation-xml", ""}:
                    return build(kid)
            return []
        kids = [out for kid in node for out in build(kid)]
        if tag not in MATH_OK:
            if tag in {"mi", "mn", "mo"} or (not kids and (node.text or "").strip()):
                el = etree.Element(f"{{{MATHML}}}mtext")
                el.text = text_of(node)
                return [el]
            # An unknown wrapper: a single mrow keeps the parent's arity right.
            tag = "mrow"
        el = etree.Element(f"{{{MATHML}}}{tag}")
        for key, val in node.attrib.items():
            if key in MATH_ATTRS:
                el.set(key, val)
        if tag == "menclose":
            # A longdiv menclose (the default!) makes the whole book fixed-layout.
            good = [n for n in (node.get("notation") or "").split() if n in SAFE_NOTATIONS]
            if good:
                el.set("notation", " ".join(good))
            else:
                el = etree.Element(f"{{{MATHML}}}mrow")
        if tag in {"mi", "mn", "mo", "mtext", "ms"}:
            el.text = "".join(node.itertext())
        else:
            el.extend(kids)
        return [el]

    built = build(math)
    out = built[0] if built else etree.Element(f"{{{MATHML}}}math")
    if math.get("display") != "block":
        out.attrib.pop("display", None)
    alt = math.get("alttext")
    if alt:
        out.set("alttext", alt)
    return out


# ---------------------------------------------------------------- tables

def _spanned_tables(root):
    """LaTeXML writes some tables as span.ltx_tabular/ltx_tr/ltx_td."""
    for cls, tag in (("ltx_tabular", "table"), ("ltx_thead", "thead"),
                     ("ltx_tbody", "tbody"), ("ltx_tfoot", "tfoot"), ("ltx_tr", "tr")):
        for el in by_class(root, cls):
            if local(el) in {"span", "div"}:
                el.tag = tag
    for el in by_class(root, "ltx_td"):
        if local(el) in {"span", "div"}:
            el.tag = "th" if "ltx_th" in classes(el) else "td"


def _flatten_nested(root):
    """Nested tables are unsupported: turn inner ones into line-broken text."""
    for inner in root.xpath(".//td//table | .//th//table"):
        if inner.getparent() is None:
            continue
        rows = inner.xpath(".//tr")
        repl = etree.Element("span")
        for i, row in enumerate(rows):
            if i:
                etree.SubElement(repl, "br")
            for j, cell in enumerate(row.xpath("./td|./th")):
                piece = etree.SubElement(repl, "span")
                piece.text = (" " if j else "") + (cell.text or "")
                piece.extend(list(cell))
        repl.tail = inner.tail
        inner.getparent().replace(inner, repl)


def grid_of(table) -> tuple[list, int]:
    """Return (rows, column count), honouring colspan and rowspan."""
    rows = table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")
    taken: dict[tuple[int, int], bool] = {}
    ncols = 0
    for r, row in enumerate(rows):
        c = 0
        for cell in row.xpath("./td|./th"):
            while taken.get((r, c)):
                c += 1
            cs = max(1, _int(cell.get("colspan")))
            rs = min(max(1, _int(cell.get("rowspan"))), len(rows) - r)
            for dr in range(rs):
                for dc in range(cs):
                    taken[(r + dr, c + dc)] = True
            c += cs
        ncols = max(ncols, c)
    ncols = max([ncols] + [c + 1 for _, c in taken])
    return rows, ncols


def _int(val, default=1) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def normalise_table(table) -> list:
    """Give a data table one thead/tbody, sane spans, and split it if huge."""
    rows, ncols = grid_of(table)
    if not rows or not (text_of(table) or table.xpath(".//img|.//math")):
        return []
    head_n = 0
    explicit = table.xpath("./thead/tr")
    if explicit:
        head_n = len(explicit)
    else:
        for row in rows:
            cells = row.xpath("./td|./th")
            if cells and all(local(c) == "th" and "ltx_th_row" not in classes(c)
                             for c in cells):
                head_n += 1
            else:
                break
        if not head_n:
            head_n = _header_by_rule(rows)
    # A header cell spanning past the header must not be cut from the body.
    for r in range(head_n):
        for cell in rows[r].xpath("./td|./th") if r < len(rows) else []:
            head_n = max(head_n, min(len(rows), r + _int(cell.get("rowspan"))))
    if head_n >= len(rows):
        head_n = 0

    for r, row in enumerate(rows):
        for cell in row.xpath("./td|./th"):
            for name, limit in (("colspan", ncols), ("rowspan", len(rows) - r)):
                n = min(_int(cell.get(name)), limit)
                cell.attrib.pop(name, None)
                if n > 1:
                    cell.set(name, str(n))
            if r < head_n:
                cell.tag = "th"

    head, body = rows[:head_n], rows[head_n:]
    chunks = _chunk(body, sum(_size(r)[0] for r in head), sum(_size(r)[1] for r in head))
    out = []
    for chunk in chunks:
        new = etree.Element("table")
        cls = ["data"]
        if ncols > 6:
            cls.append("wide")
        new.set("class", " ".join(cls))
        if head:
            th = etree.SubElement(new, "thead")
            th.extend(copy.deepcopy(head))
        tb = etree.SubElement(new, "tbody")
        tb.extend(chunk)
        out.append(new)
    return out


def _header_by_rule(rows) -> int:
    """LaTeX papers mark the header with a \\midrule: find the first rule
    below the top line and treat everything above it as the header."""
    def ruled(row):
        cells = row.xpath("./td|./th")
        return bool(cells) and all(
            classes(c) & {"ltx_border_t", "ltx_border_tt"} for c in cells)

    for i, row in enumerate(rows[1:5], start=1):
        if ruled(row):
            return i
    return 0


def _size(row) -> tuple[int, int]:
    return len(row.xpath("./td|./th")), len(text_of(row))


def _chunk(rows, head_cells, head_chars):
    chunks, cur, cells, chars, busy = [], [], head_cells, head_chars, 0
    for i, row in enumerate(rows):
        n, t = _size(row)
        # only split where no rowspan crosses the boundary
        if cur and i >= busy and (cells + n > MAX_CELLS or chars + t > MAX_CHARS):
            chunks.append(cur)
            cur, cells, chars = [], head_cells, head_chars
        cur.append(row)
        cells, chars = cells + n, chars + t
        for cell in row.xpath("./td|./th"):
            busy = max(busy, i + _int(cell.get("rowspan")))
    if cur:
        chunks.append(cur)
    return chunks or [[]]


# ---------------------------------------------------------------- equations

def _equations(root):
    """Equation layout tables become a div per line, number on the right."""
    for table in by_class(root, "ltx_eqn_table"):
        if table.getparent() is None:
            continue
        holder = etree.Element("div")
        holder.set("class", "equations")
        if table.get("id"):
            holder.set("id", table.get("id"))
        for row in table.xpath(".//tr"):
            maths = [m for m in row.iter() if local(m) == "math"]
            extra = [t for t in by_class(row, "ltx_text") if not
                     [m for m in t.iter() if local(m) == "math"]]
            tags = by_class(row, "ltx_tag_equation") or by_class(row, "ltx_tag_equationgroup")
            if not maths and not extra:
                continue
            div = etree.SubElement(holder, "div")
            div.set("class", "equation")
            if row.get("id"):
                div.set("id", row.get("id"))
            if maths:
                # aligned pieces of one row are joined so they reflow together
                first = maths[0]
                if len(maths) > 1:
                    joined = etree.Element("math")
                    joined.set("display", "block")
                    mrow = etree.SubElement(joined, "mrow")
                    for m in maths:
                        for kid in clean_math(m):
                            mrow.append(kid)
                    alt = " ".join(filter(None, (m.get("alttext") for m in maths)))
                    if alt:
                        joined.set("alttext", alt)
                    first = joined
                else:
                    first.set("display", "block")
                    first.tail = None
                div.append(first)
            else:
                for e in extra:
                    e.tail = " "
                    div.append(e)
            if tags:
                num = etree.SubElement(div, "span")
                num.set("class", "eqno")
                num.text = "\u2003" + text_of(tags[0])
        holder.tail = table.tail
        table.getparent().replace(table, holder)


# ---------------------------------------------------------------- notes, text

def _footnotes(root):
    """Collect inline notes at the end, linked both ways."""
    notes = []
    for note in by_class(root, "ltx_note"):
        if note.getparent() is None:
            continue
        content = by_class(note, "ltx_note_content")
        if not content or "ltx_role_footnotemark" in classes(note):
            mark = by_class(note, "ltx_note_mark")
            sup = etree.Element("sup")
            sup.text = text_of(mark[0]) if mark else ""
            sup.tail = note.tail
            note.getparent().replace(note, sup)
            continue
        body = content[0]
        for junk in (by_class(body, "ltx_note_mark") + by_class(body, "ltx_tag_note")
                     + by_class(body, "ltx_note_type")):
            remove(junk)
        n = len(notes) + 1
        sup = etree.Element("sup")
        sup.set("id", f"fnref{n}")
        link = etree.SubElement(sup, "a")
        link.set("href", f"#fn{n}")
        link.text = str(n)
        sup.tail = note.tail
        note.getparent().replace(note, sup)
        p = etree.Element("p")
        p.set("id", f"fn{n}")
        p.set("class", "footnote")
        back = etree.SubElement(p, "a")
        back.set("href", f"#fnref{n}")
        back.text = f"{n}."
        back.tail = " "
        body.tag = "span"
        body.tail = None
        p.append(body)
        notes.append(p)
    if notes:
        sec = etree.SubElement(root, "section")
        h = etree.SubElement(sec, "h2")
        h.text = "Notes"
        sec.extend(notes)


FONT = {"ltx_font_bold": "strong", "ltx_font_italic": "em",
        "ltx_font_typewriter": "code"}


def _fonts(root):
    for cls, tag in FONT.items():
        for el in by_class(root, cls):
            if local(el) == "span" and not _has_block(el):
                el.tag = tag


def _has_block(el) -> bool:
    return any(local(k) in BLOCK for k in el.iterdescendants())


def _semantic_classes(root):
    """Translate the LaTeXML classes we style into our own short names."""
    names = {"ltx_abstract": "abstract", "ltx_bibitem": "bibitem",
             "ltx_theorem": "theorem", "ltx_proof": "proof",
             "ltx_align_left": "l", "ltx_align_right": "r",
             "ltx_listing": "listing", "ltx_listingline": "line"}
    ours = {"equations", "equation", "eqno", "footnote", "authors", "data",
            "wide", "abstract", "formula-image", "source", "caption", "original"}
    for el in root.iter():
        if not isinstance(el.tag, str) or local(el) == "math":
            continue
        have = classes(el)
        new = [v for k, v in names.items() if k in have] + sorted(have & ours)
        el.attrib.pop("class", None)
        if new:
            el.set("class", " ".join(dict.fromkeys(new)))


def clean_body(root, warnings: list[str]) -> etree._Element:
    """Clean a parsed HTML fragment in place and return an XHTML <body>."""
    for el in list(root.iter()):
        if isinstance(el.tag, str) and "ltx_ERROR" in classes(el):
            warnings.append(f"source has an unconverted LaTeX command: {text_of(el)[:60]}")
    for el in list(root.iter()):
        if not isinstance(el.tag, str) or local(el) in DROP:
            if el is not root:
                remove(el)

    _equations(root)
    _footnotes(root)
    _spanned_tables(root)
    _flatten_nested(root)
    for table in root.xpath(".//table"):
        new = normalise_table(table)
        parent = table.getparent()
        at = parent.index(table)
        tail = table.tail
        parent.remove(table)
        for i, t in enumerate(new):
            parent.insert(at + i, t)
        if new:
            if table.get("id"):
                new[0].set("id", table.get("id"))
            new[-1].tail = tail
        elif tail and tail.strip():
            keep = etree.Element("span")
            keep.text = tail
            parent.insert(at, keep)
        if len(new) > 1:
            warnings.append(f"split a very large table into {len(new)} parts")
    # Amazon does not support captions below via CSS; captions go on top.
    for fig in root.iter("figure"):
        caps = fig.xpath("./figcaption")
        if caps and fig.xpath(".//table"):
            cap = caps[0]
            tail, cap.tail = cap.tail, None
            fig.remove(cap)
            fig.insert(0, cap)
            cap.tail = tail
    # HTML would collapse the spaces in code. Keep indentation and alignment,
    # but leave one breakable space between words so long lines can wrap.
    for data in by_class(root, "ltx_listing_data"):  # a download link
        remove(data)
    for ln in by_class(root, "ltx_listingline"):
        spaces = by_class(ln, "ltx_lst_space")
        for sp in spaces:
            n = len(sp.text or "")
            leading = sp is spaces[0] and "".join(
                ln.itertext()).lstrip("\n").startswith(" ")
            sp.text = "\u00a0" * (n if leading else n - 1) + ("" if leading else " " * bool(n))
    _fonts(root)
    for br in root.xpath(".//td//br[last()] | .//th//br[last()]"):
        if br.getnext() is None and not (br.tail or "").strip():
            remove(br)
    _semantic_classes(root)
    body = _to_xhtml(root)
    _fix_nesting(body)
    _fix_links(body)
    return body


def _to_xhtml(root) -> etree._Element:
    """Rebuild in the XHTML namespace keeping whitelisted tags/attributes."""
    def convert(node, parent):
        for kid in node:
            if not isinstance(kid.tag, str):
                _append_text(parent, kid.tail)
                continue
            tag = local(kid).lower()
            if tag == "math":
                parent.append(clean_math(kid))
                _append_text(parent, kid.tail)
                continue
            if tag == "svg":  # handled earlier by sources that can rasterise
                _append_text(parent, kid.tail)
                continue
            if tag not in KEEP:
                if tag in {"article", "main"}:
                    tag = "div"
                else:
                    _append_text(parent, kid.text)
                    convert(kid, parent)
                    _append_text(parent, kid.tail)
                    continue
            el = etree.SubElement(parent, f"{{{XHTML}}}{tag}")
            for key in ("id", "class"):
                if kid.get(key):
                    el.set(key, kid.get(key))
            for key in ATTRS.get(tag, ()):
                if kid.get(key) is not None:
                    el.set(key, kid.get(key))
            el.text = _safe(kid.text)
            convert(kid, el)
            _append_text(parent, kid.tail)

    body = etree.Element(f"{{{XHTML}}}body", nsmap={None: XHTML})
    body.text = _safe(root.text)
    convert(root, body)
    return body


def _safe(s):
    """Drop characters that are illegal in XML."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", s) if s else s


def _append_text(parent, s):
    s = _safe(s)
    if not s:
        return
    if len(parent):
        parent[-1].tail = (parent[-1].tail or "") + s
    else:
        parent.text = (parent.text or "") + s


def _fix_nesting(body):
    """XHTML forbids blocks inside <p>, <span> etc.; make those into divs."""
    inline = set("p span em strong b i u s sub sup code cite q small a "
                 "h1 h2 h3 h4 h5 h6".split())
    for el in list(body.iter()):
        if local(el) in inline and isinstance(el.tag, str) and \
                el.tag.startswith(f"{{{XHTML}}}") and _has_block(el):
            if local(el) in {"a", "sub", "sup", "em", "strong", "code", "b", "i",
                             "u", "s", "cite", "q", "small"}:
                unwrap(el)
            else:
                el.tag = f"{{{XHTML}}}div"
    # lists may only hold <li>
    for lst in list(body.iter(f"{{{XHTML}}}ul", f"{{{XHTML}}}ol")):
        for kid in list(lst):
            if local(kid) != "li":
                li = etree.Element(f"{{{XHTML}}}li")
                lst.replace(kid, li)
                li.append(kid)
        if not len(lst):
            remove(lst)
    # a figcaption must be the only one, and first or last in its figure
    for cap in list(body.iter(f"{{{XHTML}}}figcaption")):
        fig = cap.getparent()
        if (local(fig) != "figure" or len(fig.findall(cap.tag)) > 1
                or fig.index(cap) not in {0, len(fig) - 1}):
            cap.tag = f"{{{XHTML}}}div"
            cap.set("class", "caption")


def _fix_links(body):
    """Make ids unique and valid, and drop links that point nowhere."""
    seen, rename = set(), {}
    for el in body.iter():
        old = el.get("id") if isinstance(el.tag, str) else None
        if old is None:
            continue
        new = re.sub(r"[^\w.-]", "_", old)
        if not re.match(r"[A-Za-z_]", new):
            new = "x" + new
        if new in seen:
            del el.attrib["id"]
            continue
        seen.add(new)
        rename[old] = new
        el.set("id", new)
    for a in list(body.iter(f"{{{XHTML}}}a")):
        href = a.get("href") or ""
        frag = href.split("#", 1)[1] if "#" in href else None
        if href.startswith("#"):
            if frag in rename:
                a.set("href", "#" + rename[frag])
            else:
                unwrap(a)
        elif not re.match(r"(https?|mailto):[^\s]+$", href):
            unwrap(a)


def parse_fragment(markup: str):
    """Parse HTML text into a <div> holding it."""
    return html.fragment_fromstring(markup, create_parent="div")
