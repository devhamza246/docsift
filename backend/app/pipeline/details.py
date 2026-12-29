"""The open list of details that no fixed field holds. Best effort: a bad entry is dropped, never an error."""

import re
from typing import Any

from app.pipeline.confidence import _digit_tokens_in_source, _norm

MAX_ENTRIES = 100  # the prompt asks for 40; this only bounds what is stored
MAX_LABEL = 120
MAX_VALUE = 500
# Postgres JSONB cannot hold NUL or lone surrogates; other control characters are never part of a detail
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]+")


def _clean(text: Any, limit: int) -> str:
    if isinstance(text, bool) or not isinstance(text, (str, int, float)):
        return ""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", str(text))).strip()[:limit]


def parse_details(raw: Any, pages: list[int], source_text: str | None) -> list[dict]:
    """Entries as {label, value, page, found}.

    `pages` are the pages of this document. `found` is False when a number of the value is not in the text of
    the document, and None when there is no text to compare with (`source_text` is None: a scan).
    """
    source = _norm(source_text) if source_text is not None else None
    out: list[dict] = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        label, value = _clean(item.get("label"), MAX_LABEL), _clean(item.get("value"), MAX_VALUE)
        page = item.get("page")
        if isinstance(page, bool) or page not in pages:
            page = pages[0] if len(pages) == 1 else None
        if not value or (label, value, page) in seen:
            continue
        seen.add((label, value, page))
        found = None if source is None else _digit_tokens_in_source(_norm(value), source)
        out.append({"label": label, "value": value, "page": page, "found": found})
        if len(out) == MAX_ENTRIES:
            break
    return out
