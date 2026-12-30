"""Image conversion for a 7-inch, 1264x1680 greyscale screen."""

from __future__ import annotations

import io
import re

from PIL import Image

MAX_W, MAX_H = 1680, 1680  # long edge of an Oasis, so landscape stays sharp


def to_kindle(data: bytes) -> tuple[bytes, str]:
    """Flatten transparency, cap the size, return (bytes, extension)."""
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    fmt = im.format
    if im.mode in {"RGBA", "LA", "PA"} or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, "white")
        im = Image.alpha_composite(bg, im).convert("RGB")
    elif im.mode not in {"RGB", "L"}:
        im = im.convert("RGB")
    im.thumbnail((MAX_W, MAX_H), Image.LANCZOS)
    out = io.BytesIO()
    if fmt == "JPEG":
        im.save(out, "JPEG", quality=90)
        return out.getvalue(), ".jpg"
    im.save(out, "PNG", optimize=True)
    return out.getvalue(), ".png"


# lxml's HTML parser lowercases these; SVG is case-sensitive.
_CASE = {"viewbox": "viewBox", "preserveaspectratio": "preserveAspectRatio",
         "markerwidth": "markerWidth", "markerheight": "markerHeight",
         "refx": "refX", "refy": "refY", "gradientunits": "gradientUnits",
         "gradienttransform": "gradientTransform", "patternunits": "patternUnits",
         "clippathunits": "clipPathUnits", "clippath": "clipPath",
         "foreignobject": "foreignObject", "lineargradient": "linearGradient",
         "radialgradient": "radialGradient", "markerunits": "markerUnits",
         "patterntransform": "patternTransform", "textlength": "textLength"}


def restore_svg_case(markup: str) -> str:
    return re.sub(r"(?<=[\s<(/#])(" + "|".join(_CASE) + r")(?=[\s=>])",
                  lambda m: _CASE[m.group(1)], markup)


def rasterise_svg(markup: str) -> bytes:
    import resvg_py

    data = resvg_py.svg_to_bytes(svg_string=markup, width=1400, background="white",
                                 dpi=96)
    return bytes(data)
