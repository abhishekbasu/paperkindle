"""Recover text with sub/superscripts, bold and italics from PDF characters.

Layout parsers return flat text, so 10^-9 comes back as "10-9". The PDF itself
knows the size and baseline of every character, which is enough to do better.
"""

from __future__ import annotations

import ctypes
import re
from collections import Counter
from dataclasses import dataclass
from html import escape
from math import hypot

import pypdfium2 as pdfium
import pypdfium2.raw as raw


@dataclass(slots=True)
class Char:
    text: str
    x: float      # origin
    y: float      # baseline
    left: float
    right: float
    mid: float    # vertical centre of the glyph
    size: float
    font: str
    start: float = 0.0  # left and right including side bearings, for spacing
    end: float = 0.0
    frac: str = ""      # "num" or "den" when part of an inline fraction


def is_private(ch: str) -> bool:
    """Glyphs with no Unicode meaning, e.g. pieces of a tall bracket."""
    return "\ue000" <= ch <= "\uf8ff" or ch == "\ufffd"


class PageChars:
    def __init__(self, page: pdfium.PdfPage):
        self.height = page.get_height()
        tp = page.get_textpage()
        self.chars: list[Char] = []
        n = tp.count_chars()
        buf = ctypes.create_string_buffer(256)
        flags = ctypes.c_int()
        x, y = ctypes.c_double(), ctypes.c_double()
        m = raw.FS_MATRIX()
        skip = False
        for i in range(n):
            if skip:
                skip = False
                continue
            code = raw.FPDFText_GetUnicode(tp, i)
            if 0xD800 <= code < 0xDC00 and i + 1 < n:  # surrogate pair
                low = raw.FPDFText_GetUnicode(tp, i + 1)
                code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                skip = True
            if code in (0, 0xFFFE, 0xFFFF):
                continue
            if code == 2:  # pdfium's marker for a line-end hyphen
                code = ord("-")
            if raw.FPDFText_IsGenerated(tp, i) == 1:
                continue
            left, bottom, right, top = tp.get_charbox(i)
            start, _, end, _ = tp.get_charbox(i, loose=True)
            raw.FPDFText_GetCharOrigin(tp, i, x, y)
            size = raw.FPDFText_GetFontSize(tp, i)
            if raw.FPDFText_GetMatrix(tp, i, m):
                size *= hypot(m.c, m.d) or 1
            raw.FPDFText_GetFontInfo(tp, i, buf, 256, flags)
            font = buf.value.decode("utf-8", "replace").split("+")[-1]
            self.chars.append(Char(chr(code), x.value, y.value, left, right,
                                   (bottom + top) / 2, size, font,
                                   min(start, left), max(end, right)))
        self._fractions(page)

    def _fractions(self, page):
        """Tag characters stacked above and below a short horizontal rule."""
        rules = []
        for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=3):
            l, b, r, t = obj.get_bounds()
            if t - b < 1.2 and 2 < r - l < 80:
                rules.append((l, (b + t) / 2, r))
        for l, y, r in sorted(rules, key=lambda q: -q[1]):  # bar before radical's
            near = [c for c in self.chars if c.text.strip() and not c.frac
                    and l - 1 <= (c.left + c.right) / 2 <= r + 1
                    and abs(c.mid - y) < 0.95 * c.size]
            num = [c for c in near if c.mid > y]
            den = [c for c in near if c.mid < y]
            if not num or not den:
                continue
            # Inline fractions are set small; full-size neighbours mean the
            # rule is an underline or a table line.
            line = [c.size for c in self.chars
                    if abs(c.mid - y) < 6 and l - 40 < c.left < r + 40]
            # No neighbours at all means the rule just separates large text.
            if not line or max(c.size for c in num + den) > 0.85 * max(line):
                continue
            for c in num:
                c.frac = "num"
            for c in den:
                c.frac = "den"

    def within(self, l: float, b: float, r: float, t: float, pad=1.0) -> list[Char]:
        """Characters centred in a box given in PDF (bottom-left) coordinates."""
        return [c for c in self.chars
                if l - pad <= (c.left + c.right) / 2 <= r + pad
                and b - pad <= c.mid <= t + pad]


BOLD = re.compile(r"bold|black|cmbx|medi(?!um)|heavy|semibold|-bd|\.b$", re.I)
ITALIC = re.compile(r"ital|obli|slant|cmti|cmmi|cmsl|-it\b|\.i$", re.I)


def style_of(c: Char) -> tuple[str, ...]:
    return tuple(t for t, rx in (("strong", BOLD), ("em", ITALIC)) if rx.search(c.font))


def rich_text(chars: list[Char], vocab: Counter | None = None,
              styles: bool = True) -> tuple[str, str]:
    """Return (html, plain text) for the characters of one block."""
    chars = _order_fractions([c for c in chars if not is_private(c.text)])
    ink = [c for c in chars if c.text.strip()]
    if not ink:
        return "", ""
    sizes = Counter(round(c.size * 2) / 2 for c in ink)
    body = sizes.most_common(1)[0][0] or 10.0
    # In a short cell such as x^2 or d_model scripts can outnumber the body.
    if len(ink) < 25:
        body = max(sizes)
    levels = sorted({round(c.y, 1) for c in ink if c.size > 0.85 * body})

    def shift(c: Char) -> str:
        if c.frac:
            return "sup" if c.frac == "num" else "sub"
        if c.size > 0.85 * body or not levels:
            return ""
        d = min((c.y - lv for lv in levels), key=abs)
        if abs(d) > body:
            return ""
        return "sup" if d > 0.15 * body else "sub" if d < -0.07 * body else ""

    def line(c: Char) -> float:
        return min(levels, key=lambda lv: abs(c.y - lv)) if levels else c.y

    runs: list[list] = []  # [text, shift, styles]
    prev = None
    gap = False
    for c in chars:
        if not c.text.strip():
            gap = True
            continue
        sh, st = shift(c), style_of(c) if styles else ()
        space = gap
        gap = False
        if prev is not None:
            new_line = (abs(line(c) - line(prev)) > 0.5 * body
                        and c.left < prev.left)
            if new_line:
                space = True
                if runs[-1][0].endswith("-") and c.text.islower():
                    space = False
                    if not _keep_hyphen(runs, chars, c, vocab):
                        runs[-1][0] = runs[-1][0][:-1]
            elif c.start - prev.end > 0.12 * body:
                space = True
            if c.frac == "den" and prev.frac == "num":
                space = False
                runs.append(["\u2044", "", st])
        if space and runs:
            runs[-1][0] += " "
        if runs and runs[-1][1] == sh and runs[-1][2] == st:
            runs[-1][0] += c.text
        else:
            runs.append([c.text, sh, st])
        prev = c
    # a block that is all bold (e.g. a heading) needs no markup
    if len({r[2] for r in runs}) == 1:
        for r in runs:
            r[2] = ()
    out = []
    for text, sh, st in runs:
        core = text.rstrip()
        piece = escape(core, quote=False)
        for tag in st:
            piece = f"<{tag}>{piece}</{tag}>"
        if sh:
            piece = f"<{sh}>{piece}</{sh}>"
        out.append(piece + text[len(core):])
    return "".join(out).strip(), "".join(r[0] for r in runs).strip()


def _order_fractions(chars: list[Char]) -> list[Char]:
    """Put each fraction's numerator before its denominator."""
    out, i = [], 0
    while i < len(chars):
        if not chars[i].frac:
            out.append(chars[i])
            i += 1
            continue
        j = i
        while j < len(chars) and (chars[j].frac or not chars[j].text.strip()):
            j += 1
        group = [c for c in chars[i:j] if c.frac]
        # side-by-side fractions: split where the x ranges separate
        group.sort(key=lambda c: (-round(c.y / 40), c.left))
        clusters: list[list[Char]] = []
        for c in group:
            if clusters and c.left < max(o.right for o in clusters[-1]) + 1.5:
                clusters[-1].append(c)
            else:
                clusters.append([c])
        for cl in clusters:
            out += [c for c in cl if c.frac == "num"] + [c for c in cl if c.frac == "den"]
        out += [c for c in chars[j - 1:j] if not c.text.strip()]
        i = j
    return out


def _keep_hyphen(runs, chars, c, vocab) -> bool:
    """self-/attention keeps its hyphen, atten-/tion does not."""
    if not vocab:
        return False
    before = re.search(r"([A-Za-z]+)-$", "".join(r[0] for r in runs))
    i = next(k for k, o in enumerate(chars) if o is c)
    after = re.match(r"[a-z]+", "".join(o.text for o in chars[i:i + 30]))
    if not before or not after:
        return False
    a, b = before.group(1).lower(), after.group(0)
    if vocab[a + b]:
        return False
    return vocab[f"{a}-{b}"] > 0 or (vocab[a] > 1 and vocab[b] > 1)


def vocabulary(pages: list[PageChars]) -> Counter:
    """Words and hyphenated words seen inside a line, for dehyphenation."""
    words: Counter = Counter()
    for page in pages:
        cur: list[str] = []
        prev = None
        for c in page.chars + [Char(" ", 0, 0, 0, 0, 0, 1, "")]:
            brk = (not c.text.strip() or prev is None
                   or abs(c.y - prev.y) > 1 or c.start - prev.end > 0.12 * c.size)
            if brk and cur:
                word = "".join(cur).lower()
                if not word.endswith("-"):
                    for w in re.findall(r"[a-z]+(?:-[a-z]+)*", word):
                        words[w] += 1
                cur = []
            if c.text.strip():
                cur.append(c.text)
                prev = c
    return words
