import zipfile
from collections import Counter
from types import SimpleNamespace as NS

import pytest
from lxml import etree, html

from paperkindle import arxiv
from paperkindle.chars import Char, PageChars, rich_text
from paperkindle.clean import Paper, clean_body, grid_of, local, parse_fragment
from paperkindle.epub import write_epub
from paperkindle.pdf import STAMP, _columns_line_up, _merged, heading_level


def clean(markup):
    warnings = []
    body = clean_body(parse_fragment(markup), warnings)
    return body, etree.tostring(body, encoding="unicode"), warnings


def line(text, x=0.0, y=100.0, size=10.0, font="Times"):
    out = []
    for ch in text:
        out.append(Char(ch, x, y, x, x + size / 2, y + size / 3, size, font, x, x + size / 2))
        x += size / 2
    return out


# -- math

def test_longdiv_never_survives():
    for attr in ("", ' notation="longdiv"'):
        _, out, _ = clean(f"<p><math><menclose{attr}><mi>x</mi></menclose></math></p>")
        assert "menclose" not in out and ">x<" in out


def test_annotation_and_unsupported_tags_removed():
    _, out, _ = clean("<p><math><semantics><maction><mi>x</mi><mi>y</mi></maction>"
                      "<annotation>TEX</annotation></semantics></math></p>")
    assert "TEX" not in out and "maction" not in out and "semantics" not in out


def test_fraction_keeps_two_children():
    body, _, _ = clean("<p><math><mfrac><semantics><mi>a</mi></semantics><mi>b</mi>"
                       "</mfrac></math></p>")
    assert len(body.find(".//{*}mfrac")) == 2


def test_equation_table_becomes_one_math_with_number():
    body, out, _ = clean(
        '<table class="ltx_equation ltx_eqn_table"><tr class="ltx_eqn_row">'
        '<td><math><mi>a</mi></math></td><td><math><mo>=</mo><mi>b</mi></math></td>'
        '<td><span class="ltx_tag ltx_tag_equation">(7)</span></td></tr></table>')
    assert body.find(".//{*}table") is None
    assert len(body.findall(".//{*}math")) == 1 and "(7)" in out


# -- tables

def test_nested_table_is_flattened_without_losing_text():
    body, _, _ = clean("<table><tr><td><table><tr><td>a</td></tr><tr><td>b</td></tr>"
                       "</table></td><td>c</td></tr></table>")
    assert len(body.findall(".//{*}table")) == 1
    cells = body.findall(".//{*}td")
    assert ["".join(c.itertext()).strip() for c in cells] == ["ab", "c"]


def test_spans_survive_and_are_clamped():
    body, _, _ = clean('<table><tr><th colspan="9">h</th></tr>'
                       '<tr><td rowspan="5">a</td><td>b</td></tr></table>')
    spans = [(c.get("colspan"), c.get("rowspan")) for c in body.iter("{*}td", "{*}th")]
    assert (None, "5") not in spans


def test_header_found_from_midrule():
    row = '<tr>{}</tr>'.format
    cell = '<td class="ltx_td {}">{}</td>'.format
    body, _, _ = clean("<table>" + row(cell("ltx_border_tt", "A"))
                       + row(cell("ltx_border_t", 1)) + row(cell("", 2)) + "</table>")
    assert "".join(body.find(".//{*}thead").itertext()) == "A"
    assert "".join(body.find(".//{*}tbody").itertext()) == "12"


def test_huge_table_is_split_and_complete():
    rows = "".join(f"<tr><td>{i}</td><td>v</td></tr>" for i in range(2000))
    body, _, warnings = clean(f"<table><thead><tr><th>n</th><th>v</th></tr></thead>{rows}</table>")
    tables = body.findall(".//{*}table")
    assert len(tables) > 1 and warnings
    assert all(t.find("{*}thead") is not None for t in tables)
    assert sum(len(t.findall("{*}tbody/{*}tr")) for t in tables) == 2000


def test_grid_counts_spans():
    t = html.fragment_fromstring('<table><tr><td rowspan="2">a</td><td colspan="2">b</td></tr>'
                                 "<tr><td>c</td><td>d</td></tr></table>")
    assert grid_of(t)[1] == 3


def _cell(col, l, r, text="1"):
    return NS(start_col_offset_idx=col, col_span=1, text=text, bbox=NS(l=l, r=r))


def test_shifted_table_value_is_detected():
    good = [_cell(c, c * 50, c * 50 + 20) for c in range(3) for _ in range(4)]
    assert _columns_line_up(good)
    assert not _columns_line_up(good + [_cell(0, 100, 120)])


def test_run_together_cells_are_detected():
    assert _merged("73.2 76.5 79.0 70.9") and _merged("33.1 [41] 13.3") and _merged("8.8 11.7")
    for fine in ("7.54 (7.72±0.16)", "3.3 · 10 18", "27.94", "07+12", "ResNet 101", ""):
        assert not _merged(fine), fine


def test_code_keeps_indentation_but_can_wrap():
    sp = '<span class="ltx_lst_space">{}</span>'.format
    body, _, _ = clean('<div class="ltx_listing"><div class="ltx_listing_data"><a href="data:x">D</a></div>'
                       f'<div class="ltx_listingline">{sp("  ")}<span>a</span>{sp(" ")}<span>b</span>{sp("   ")}c</div></div>')
    assert "".join(body.itertext()) == "\u00a0\u00a0a b\u00a0\u00a0 c"


# -- links, figures

def test_dangling_links_unwrapped_and_ids_unique():
    body, out, _ = clean('<p id="a:1">x</p><p id="a:1">y</p><a href="#a:1">k</a><a href="#no">n</a>')
    ids = [e.get("id") for e in body.iter() if e.get("id")]
    assert len(ids) == len(set(ids)) == 1
    assert [a.get("href") for a in body.iter("{*}a")] == ["#" + ids[0]]


def test_vector_figure_in_object_tag_is_kept():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="20pt" height="10pt"><rect width="9" height="9"/></svg>'
    doc = html.fragment_fromstring(
        '<article class="ltx_document"><h1 class="ltx_title_document">T</h1><figure>'
        '<object type="image/svg+xml" data="1v1/x.svg"></object></figure></article>')
    paper = arxiv.from_latexml(doc, "https://arxiv.org/html/1", "2401.00001",
                               get=lambda u: (svg, u, "image/svg+xml"))
    assert list(paper.images) == ["fig1.png"] and not paper.warnings


# -- text from PDF characters

def test_sub_and_superscripts():
    chars = line("the value of x", 0) + line("2", 70, 104, 7) + line(" and d", 75) \
        + line("k", 105, 98, 7) + line(" in this long line", 109)
    out, _ = rich_text(chars)
    assert "x<sup>2</sup>" in out and "d<sub>k</sub>" in out


def test_rule_between_large_text_is_not_a_fraction():
    page = PageChars.__new__(PageChars)
    page.chars = line("A", 0, 110, 20) + line("B", 0, 80, 20)
    rule = NS(get_bounds=lambda: (0, 99.8, 10, 100.2))
    page._fractions(NS(get_objects=lambda **kw: [rule]))
    assert not any(c.frac for c in page.chars)


@pytest.mark.parametrize("vocab,want", [
    (Counter({"attention": 3}), "attention"),
    (Counter({"atten-tion": 2}), "atten-tion")])
def test_line_end_hyphen(vocab, want):
    out, _ = rich_text(line("we use atten-") + line("tion here", 0, 88), vocab)
    assert want in out


# -- the rest

@pytest.mark.parametrize("text,want", [
    ("1706.03762", "1706.03762"), ("arXiv:2106.09685v2", "2106.09685v2"),
    ("https://arxiv.org/pdf/2106.09685v2.pdf", "2106.09685v2"),
    ("math/0211159", "math/0211159"), ("paper.pdf", None)])
def test_parse_id(text, want):
    assert arxiv.parse_id(text) == want


def test_stamp_ignores_citations():
    assert STAMP.search("arXiv:1706.03762v7 [cs.CL] 2 Aug 2023").group(1) == "1706.03762v7"
    assert not STAMP.search("Layer normalization. arXiv:1607.06450, 2016")


def test_heading_levels():
    assert [heading_level(t) for t in ("1 Intro", "3.2 X", "3.2.1 Y", "Abstract")] == [2, 3, 4, 2]


def test_epub_layout(tmp_path):
    body, _, _ = clean("<h2>One</h2><p>x <math><mi>y</mi></math></p><h3>Sub</h3>")
    f = write_epub(Paper(title="T & <U>", authors=["A"], body=body), tmp_path / "t.epub")
    z = zipfile.ZipFile(f)
    assert z.namelist()[0] == "mimetype"
    assert z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
    assert b'properties="mathml"' in z.read("OEBPS/content.opf")
    for n in z.namelist():
        if n.endswith(("xhtml", "opf", "xml")):
            etree.fromstring(z.read(n))
