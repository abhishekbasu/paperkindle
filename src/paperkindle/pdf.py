"""Read a paper from the PDF alone, for papers arXiv has no HTML for."""

from __future__ import annotations

import io
import re
from collections import Counter
from difflib import SequenceMatcher
from html import escape
from pathlib import Path
from statistics import median

import pypdfium2 as pdfium

from .arxiv import ID
from .chars import PageChars, is_private, rich_text, vocabulary
from .clean import Paper, clean_body, parse_fragment
from .images import to_kindle

STAMP = re.compile(rf"arXiv:({ID})\s*\[[A-Za-z.-]+\]")


def arxiv_id(path: Path) -> str | None:
    """The ID from arXiv's own stamp in the first page's margin, if present."""
    with pdfium.PdfDocument(path) as doc:
        text = doc[0].get_textpage().get_text_bounded()
    m = STAMP.search(text)
    return m.group(1) if m else None


def render_first_page(data: bytes) -> bytes:
    with pdfium.PdfDocument(data) as doc:
        page = doc[0]
        scale = min(4.0, 1600 / max(page.get_width(), 1))
        return _png(page.render(scale=scale).to_pil())


def _png(im) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _parse(path: Path, ocr: bool):
    try:
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions, RapidOcrOptions, TableFormerMode)
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as e:
        raise RuntimeError("reading PDFs needs the extra parser: "
                           "uv sync --extra pdf") from e
    import os

    opts = PdfPipelineOptions()
    opts.do_ocr = ocr
    opts.ocr_options = RapidOcrOptions(backend="onnxruntime")
    opts.do_table_structure = True
    opts.table_structure_options.mode = TableFormerMode.ACCURATE
    opts.accelerator_options = AcceleratorOptions(num_threads=os.cpu_count() or 4)
    conv = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    return conv.convert(path).document


class Reader:
    def __init__(self, path: Path, doc, paper: Paper, use_chars: bool):
        self.pdf = pdfium.PdfDocument(path)
        self.doc, self.paper = doc, paper
        self.pages = [PageChars(p) for p in self.pdf] if use_chars else []
        self.vocab = vocabulary(self.pages)
        sizes = Counter(round(c.size * 2) / 2 for p in self.pages for c in p.chars)
        self.body_size = sizes.most_common(1)[0][0] if sizes else 10.0
        self.notes: list[str] = []

    # -- geometry
    def box(self, prov, bbox=None):
        b = (bbox or prov.bbox).to_bottom_left_origin(
            self.pdf[prov.page_no - 1].get_height())
        return b.l, b.b, b.r, b.t

    def crop(self, prov, pad=3.0) -> tuple[str, float]:
        """Save a picture of a region; return (image name, width in points)."""
        page = self.pdf[prov.page_no - 1]
        w, h = page.get_size()
        l, b, r, t = self.box(prov)
        l, b, r, t = max(0, l - pad), max(0, b - pad), min(w, r + pad), min(h, t + pad)
        scale = min(5.0, 1680 / max(r - l, 1))
        im = page.render(scale=scale, crop=(l, b, w - r, h - t)).to_pil()
        data, ext = to_kindle(_png(im))
        name = f"fig{len(self.paper.images) + 1}{ext}"
        self.paper.images[name] = data
        return name, r - l

    # -- text
    def text(self, item, styles=True) -> str:
        flat = item.text or getattr(item, "orig", "") or ""
        if not self.pages or not item.prov:
            return escape(flat, quote=False)
        parts, plains = [], []
        for prov in item.prov:
            chars = self.pages[prov.page_no - 1].within(*self.box(prov))
            rich, plain = rich_text(chars, self.vocab, styles)
            if parts and re.search(r"\w-$", plains[-1]) and plain[:1].islower():
                parts[-1], plains[-1] = parts[-1][:-1], plains[-1][:-1]
            elif parts:
                parts.append(" ")
                plains.append(" ")
            parts.append(rich)
            plains.append(plain)
        plain = "".join(plains)
        return "".join(parts) if _agree(plain, flat) else escape(flat, quote=False)

    def caption(self, item) -> str:
        caps = [self.text(ref.resolve(self.doc)) for ref in item.captions]
        return f"<figcaption>{' '.join(caps)}</figcaption>" if caps else ""

    # -- blocks
    def table(self, item) -> str:
        prov = item.prov[0]
        cap = self.caption(item)
        data = item.data
        grid: dict[tuple[int, int], str] = {}
        covered: set[tuple[int, int]] = set()
        got: Counter = Counter()
        head = 0
        cells = sorted(data.table_cells, key=lambda c: (c.start_row_offset_idx, c.start_col_offset_idx))
        numeric = _numeric_columns(cells)
        for cell in cells:
            html, plain = escape(cell.text or "", quote=False), cell.text or ""
            if self.pages and cell.bbox:
                chars = self.pages[prov.page_no - 1].within(*self.box(prov, cell.bbox), pad=0.5)
                rich, rich_plain = rich_text(chars, self.vocab)
                if _agree(rich_plain, plain):
                    html, plain = rich, rich_plain
            got.update(_ink(plain))
            attrs = ""
            if cell.row_span > 1:
                attrs += f' rowspan="{cell.row_span}"'
            if cell.col_span > 1:
                attrs += f' colspan="{cell.col_span}"'
            elif cell.start_col_offset_idx not in numeric and not cell.column_header:
                attrs += ' class="ltx_align_left"'
            if cell.column_header and cell.start_row_offset_idx <= head:
                head = max(head, cell.end_row_offset_idx)
            tag = "th" if cell.column_header else "td"
            at = (cell.start_row_offset_idx, cell.start_col_offset_idx)
            grid[at] = f"<{tag}{attrs}>{html}</{tag}>"
            covered |= {(r, c) for r in range(at[0], cell.end_row_offset_idx)
                        for c in range(at[1], cell.end_col_offset_idx)} - {at}
        # The parser omits empty cells; without them values slide sideways.
        rows = [[grid.get((r, c), "" if (r, c) in covered else "<td></td>")
                 for c in range(data.num_cols)] for r in range(data.num_rows)]
        ok = (bool(cells) and data.num_cols > 1 and _columns_line_up(cells)
              and not any(_merged(c.text or "") for c in cells))
        if ok and self.pages:
            region = "".join(c.text for c in self.pages[prov.page_no - 1]
                             .within(*self.box(prov), pad=0))
            want = Counter(_ink(region))
            lost = sum((want - got).values()) / max(1, sum(want.values()))
            extra = sum((got - want).values()) / max(1, sum(want.values()))
            ok = lost <= 0.02 and extra <= 0.02 and not any(map(is_private, region))
        markup = ""
        if cells:
            trs = ["<tr>" + "".join(r) + "</tr>" for r in rows]
            markup = ("<table>" + (f"<thead>{''.join(trs[:head])}</thead>" if head else "")
                      + f"<tbody>{''.join(trs[head:])}</tbody></table>")
        if not ok:
            name, _ = self.crop(prov)
            markup = (f'<div class="original"><img src="images/{name}" '
                      'alt="Picture of the original table"/></div>')
            self.paper.warnings.append(
                f"a table on page {prov.page_no} could not be read reliably; "
                "it is included as a picture")
        return f"<figure>{cap}{markup}</figure>"

    def picture(self, item) -> str:
        cap = self.caption(item)
        if not item.prov:
            return cap and f"<figure>{cap}</figure>"
        prov = item.prov[0]
        l, b, r, t = self.box(prov)
        if not cap and (r - l < 40 or t - b < 40):  # logos, ORCID icons
            return ""
        name, _ = self.crop(prov)
        return f'<figure><img src="images/{name}" alt="Figure"/>{cap}</figure>'

    def formula(self, item) -> str:
        if not item.prov:
            return f"<p>{escape(item.orig or item.text)}</p>"
        out = ""
        for prov in item.prov:
            name, width = self.crop(prov, pad=2.0)
            alt = escape(re.sub(r"\s+", " ", item.orig or "Equation"), quote=True)
            out += (f'<div class="formula-image"><img src="images/{name}" alt="{alt}" '
                    f'style="width:{width / self.body_size:.1f}em"/></div>')
        return out

    def body(self) -> str:
        from docling_core.types.doc import DocItemLabel as L
        from docling_core.types.doc import PictureItem, TableItem

        items = [i for i, _ in self.doc.iterate_items()]
        used = {ref.cref for i in items if isinstance(i, (PictureItem, TableItem))
                for ref in i.captions}
        title = next((i for i in items if i.label == L.TITLE), None) or next(
            (i for i in items[:6] if i.label == L.SECTION_HEADER
             and not re.match(r"(\d|abstract)", i.text, re.I)), None)
        out, lst = [], None
        if title is not None:
            self.paper.title = re.sub(r"\s+", " ", title.text).strip()
        out.append(f"<h1>{escape(self.paper.title)}</h1>")

        def close():
            nonlocal lst
            if lst:
                out.append(f"</{lst}>")
                lst = None

        for item in items:
            if item is title or item.self_ref in used:
                continue
            label = item.label
            if label == L.LIST_ITEM:
                if lst is None:
                    lst = "ul"
                    out.append("<ul>")
                mark = (getattr(item, "marker", "") or "").strip()
                text = self.text(item)
                if (re.search(r"\w", mark)
                        and not re.sub(r"<[^>]+>", "", text).startswith(mark)):
                    text = f"{escape(mark)} {text}"
                out.append(f"<li>{text}</li>")
                continue
            if label == L.FOOTNOTE:
                self.notes.append(self.text(item))
                continue
            close()
            if isinstance(item, TableItem):
                out.append(self.table(item))
            elif isinstance(item, PictureItem):
                out.append(self.picture(item))
            elif label == L.FORMULA:
                out.append(self.formula(item))
            elif label in (L.SECTION_HEADER, L.TITLE):
                text = self.text(item, styles=False)
                level = heading_level(item.text)
                out.append(f"<h{level}>{text}</h{level}>")
            elif label == L.CODE:
                out.append(f"<pre>{escape(item.orig or item.text)}</pre>")
            elif getattr(item, "text", ""):
                out.append(f"<p>{self.text(item)}</p>")
        close()
        if self.notes:
            out.append("<h2>Notes</h2>")
            out += [f'<p class="footnote">{n}</p>' for n in self.notes]
        return "\n".join(out)


def heading_level(text: str) -> int:
    m = re.match(r"\s*(?:\d+|[A-Z])((?:\.\d+)*)\.?\s", text)
    return min(5, 2 + m.group(1).count(".")) if m else 2


def _ink(s: str) -> str:
    # Hyphens and dots move around with line breaks and leaders.
    return re.sub(r"[^\w%+±×/]", "", s)


def _agree(a: str, b: str) -> bool:
    """Do two readings of a block hold the same text, give or take spacing?"""
    a, b = (re.sub(r"[^A-Za-z0-9]", "", s) for s in (a, b))
    if not a and not b:
        return True
    if not a or not b or not 0.85 < len(a) / len(b) < 1.18:
        return False
    if sum(((Counter(a) - Counter(b)) + (Counter(b) - Counter(a))).values()) > 0.1 * len(b) + 1:
        return False
    return SequenceMatcher(None, a, b, autojunk=False).quick_ratio() > 0.9


def _columns_line_up(cells) -> bool:
    """Is every value under the column it was assigned to, judged by position?"""
    cols: dict[int, list] = {}
    for c in cells:
        if c.bbox and c.col_span == 1 and (c.text or "").strip():
            cols.setdefault(c.start_col_offset_idx, []).append(c.bbox)
    spans = {k: (median(b.l for b in v), median(b.r for b in v)) for k, v in cols.items()}
    order = sorted(spans)
    if any(sum(spans[a]) >= sum(spans[b]) for a, b in zip(order, order[1:])):
        return False
    for k, boxes in cols.items():
        for b in boxes:
            if min(b.r, spans[k][1]) < max(b.l, spans[k][0]) - 2:  # no overlap at all
                mid = (b.l + b.r) / 2
                if min(order, key=lambda q: abs(mid - sum(spans[q]) / 2)) != k:
                    return False
    return True


def _merged(text: str) -> bool:
    """Several separate numbers in one cell: columns or rows were run together."""
    words = text.split()
    nums = [w for w in words if re.fullmatch(r"[-−+]?\d+(\.\d+)?%?", w)]
    if re.search(r"[·×=]", text):  # 3.3 · 10 18 is one number
        return False
    return len(nums) >= 3 or (len(nums) == 2 and not re.search(r"[^\W\d_]", text))


def _numeric_columns(cells) -> set[int]:
    cols: dict[int, list[bool]] = {}
    for c in cells:
        if not c.column_header and (c.text or "").strip():
            letters = sum(ch.isalpha() for ch in c.text)
            cols.setdefault(c.start_col_offset_idx, []).append(letters <= len(c.text) / 2)
    return {k for k, v in cols.items() if sum(v) >= len(v) / 2}


def load(path: Path, log=print) -> Paper:
    with pdfium.PdfDocument(path) as doc:
        n = len(doc)
        chars = sum(p.get_textpage().count_chars() for p in doc)
    scanned = chars < 200 * n
    log(f"  reading {n} pages{' with OCR' if scanned else ''}; "
        "this takes several seconds a page")
    paper = Paper(title=path.stem, source="")
    doc = _parse(path, scanned)
    reader = Reader(path, doc, paper, use_chars=not scanned)
    paper.body = clean_body(parse_fragment(reader.body()), paper.warnings)
    paper.warnings.append("read from the PDF: display equations are pictures, and "
                          "complex inline math may be imperfect")
    if scanned:
        paper.warnings.append("scanned pages went through OCR; expect errors in symbols")
    return paper
