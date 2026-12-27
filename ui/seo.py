"""Search listing text, and the build step that puts it into Streamlit's own page.

Streamlit sends every visitor the same fixed HTML ("<title>Streamlit</title>", no description) and has no setting for it,
so ui/Dockerfile runs `python seo.py` once to rewrite the installed file. Do not run it in a virtualenv you share."""

import re
from pathlib import Path

PORTFOLIO_URL = "https://hamzacodes.dev"
TITLE = "Docsift: turn PDF invoices and receipts into database rows"
DESCRIPTION = (
    "Upload a PDF invoice, receipt or service agreement and get database rows back. "
    "Each value comes with a confidence score and the quote it was read from."
)
BYLINE = f'Built by <a href="{PORTFOLIO_URL}">Hamza Hameed</a>, a Python backend and AI engineer.'

NOSCRIPT = f"""<noscript>
      <h1>Docsift</h1>
      <p>{DESCRIPTION}</p>
      <p>{BYLINE}</p>
      <p>The demo needs JavaScript to run.</p>
    </noscript>"""


def _replace_once(html: str, pattern: str, new: str, what: str) -> str:
    html, n = re.subn(pattern, lambda _: new, html, flags=re.S)
    if n != 1:
        raise SystemExit(f"seo.py: expected one {what} in Streamlit's index.html, found {n}. Did a Streamlit update change it?")
    return html


def rewrite(html: str) -> str:
    head = f'<title>{TITLE}</title>\n    <meta name="description" content="{DESCRIPTION}" />'
    html = _replace_once(html, r"<title>Streamlit</title>", head, "title")
    return _replace_once(html, r"<noscript>.*?</noscript>", NOSCRIPT, "noscript block")


if __name__ == "__main__":
    import streamlit

    index = Path(streamlit.__file__).parent / "static" / "index.html"
    index.write_text(rewrite(index.read_text(encoding="utf-8")), encoding="utf-8")
