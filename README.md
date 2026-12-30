# paperkindle

Turns academic papers into reflowable EPUBs for a Kindle, with real tables and math.

```sh
uv sync --extra pdf                      # once
uv run paperkindle paper.pdf             # a local PDF
uv run paperkindle 1706.03762            # an arXiv ID or URL
uv run paperkindle a.pdf b.pdf -o books  # several, into ./books
```

Then upload the `.epub` at https://www.amazon.com/sendtokindle. Send to Kindle does
the conversion to Amazon's own format; copying the EPUB over USB does not work.

## Example

[`examples/`](examples) has the EPUB made by `uv run paperkindle 2609.19545`.

## How it works

| Source | Used when | Equations | Tables |
|---|---|---|---|
| arXiv HTML (built from LaTeX) | the PDF carries an arXiv stamp, or you give an ID | MathML, reflows | exact |
| The PDF itself (Docling) | everything else, or `--from pdf` | display: pictures; inline: text with sub/superscripts | rebuilt and checked; a picture if the check fails |

- A stamped PDF sends only its arXiv ID to arxiv.org. `--from pdf` with a local file
  never contacts arXiv. The PDF route downloads its models on first use.
- Read the `note:` lines: they name anything that was lost or is doubtful.
- For non-arXiv papers, a preprint on arXiv gives a better result than the PDF.

## Code

- `arxiv.py` fetches and reads arXiv/ar5iv HTML
- `pdf.py`, `chars.py` read PDFs; `chars.py` recovers scripts and inline fractions
- `clean.py` holds every rule about what a Kindle can display
- `epub.py` writes the file; `images.py` prepares figures

`uv run pytest` runs the tests. The idea was inspired by
[k2pdfopt](https://github.com/clchiou/k2pdfopt); none of its code is used.

## License

The code is under the [MIT License](LICENSE). The papers in `examples/` are not; each
keeps the license listed there.
