"""Command line: paperkindle PAPER [PAPER ...] [-o DIR]"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import arxiv
from .epub import write_epub


def slug(title: str) -> str:
    s = re.sub(r"[^\w\s-]", "", title).strip()
    return re.sub(r"\s+", "_", s)[:80] or "paper"


def convert(source: str, mode: str = "auto", log=print):
    path = Path(source).expanduser()
    if path.is_file():
        from . import pdf

        ident = pdf.arxiv_id(path) if mode != "pdf" else None
        if ident:
            log(f"  this is arXiv:{ident}; using arXiv's HTML version")
            try:
                return arxiv.load(ident)
            except arxiv.NotAvailable as e:
                if mode == "arxiv":
                    raise
                log(f"  no usable HTML ({e}); reading the PDF instead")
        elif mode == "arxiv":
            raise arxiv.NotAvailable("no arXiv ID found in this PDF")
        return pdf.load(path, log=log)

    ident = arxiv.parse_id(source)
    if not ident:
        raise FileNotFoundError(f"{source} is not a file, arXiv ID or arXiv URL")
    if mode != "pdf":
        try:
            return arxiv.load(ident)
        except arxiv.NotAvailable as e:
            if mode == "arxiv":
                raise
            log(f"  no usable HTML ({e}); reading the PDF instead")
    import tempfile

    from . import pdf

    data, _, _ = arxiv.fetch(f"https://arxiv.org/pdf/{ident}")
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "paper.pdf"
        f.write_bytes(data)
        paper = pdf.load(f, log=log)
    paper.source = f"https://arxiv.org/abs/{ident}"
    return paper


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="paperkindle",
        description="Convert academic papers to reflowable EPUBs for Kindle.")
    ap.add_argument("papers", nargs="+", help="PDF file, arXiv ID or arXiv URL")
    ap.add_argument("-o", "--out", type=Path, default=Path("out"),
                    help="output folder (default: ./out)")
    ap.add_argument("--from", dest="mode", choices=["auto", "arxiv", "pdf"],
                    default="auto", help="auto: arXiv HTML when there is one, else the "
                    "PDF. pdf: never contact arXiv for a local file")
    args = ap.parse_args(argv)
    failed = 0
    for source in args.papers:
        print(source)
        try:
            paper = convert(source, args.mode)
            dest = write_epub(paper, args.out / f"{slug(paper.title)}.epub")
        except Exception as e:
            failed += 1
            print(f"  failed: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        for w in dict.fromkeys(paper.warnings):
            print(f"  note: {w}")
        print(f"  wrote {dest}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
