"""The open list of details that no fixed field holds. Best effort: a bad entry is dropped, never an error."""

import re
from typing import Any

ASKED_ENTRIES = 40  # the limit in the prompt: a list this long may have been cut
MAX_ENTRIES = 100  # only bounds what is stored
MAX_LABEL = 120
MAX_VALUE = 500
# Postgres JSONB cannot hold NUL or lone surrogates; other control characters are never part of a detail
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]+")


def _clean(text: Any, limit: int) -> str:
    if isinstance(text, bool) or not isinstance(text, (str, int, float)):
        return ""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", str(text))).strip()[:limit]


def _numbers_in(value: str, source: set[str]) -> bool:
    """Every longer number of the value is in the text. Short ones prove little: "Row 1" need not be printed."""
    return all(run in source for run in re.findall(r"\d+", value) if len(run) >= 3)


# "1,250.00", "1.250,00", "1'250" and "1,25,000" are 1250 or 125000 in a parsed amount
_GROUPING = re.compile(r"(?<=\d)(?:,(?=\d{3}(?!\d)|\d\d,\d)|[.'\u2019](?=\d{3}(?!\d)))")


def _long_numbers(text: str) -> set[str]:
    return {n for n in re.findall(r"\d+", _GROUPING.sub("", text)) if len(n) >= 3}


def numbers_left_out(reply: Any, source_text: str) -> bool:
    """True when the document prints a longer number that is nowhere in the reply (values, quotes or details).

    A check on the model's own word: in the live eval the smaller model always said that nothing was left out.
    """
    def words(x: Any) -> str:
        if isinstance(x, dict):
            x = list(x.values())
        return "\n".join(map(words, x)) if isinstance(x, list) else str(x)

    return not _long_numbers(source_text) <= _long_numbers(words(reply))


def parse_details(raw: Any, left_out: Any, pages: list[int], source_text: str | None, *, cut: bool = False) -> dict:
    """{"value": entries as {label, value, page, found}, "complete": bool}.

    `complete` is False when something may be missing: the model says so or does not say, the list reached the
    limit it was given, or an entry was cut or dropped here. The page then tells the reader.
    `cut` means that the reply hit its length limit: its last entry may be half a value, so it is dropped.

    `pages` are the pages of this document. `found` is False when a number of the value is not in the text of
    the document, and None when there is no text to compare with (`source_text` is None: a scan).
    """
    source = set(re.findall(r"\d+", source_text)) if source_text is not None else None
    if cut and isinstance(raw, list):
        raw = raw[:-1]
    complete = not cut and left_out is False and isinstance(raw, list) and len(raw) < ASKED_ENTRIES
    out: list[dict] = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            complete = False
            continue
        label, value = _clean(item.get("label"), MAX_LABEL), _clean(item.get("value"), MAX_VALUE)
        page = item.get("page")
        if isinstance(page, bool) or page not in pages:
            page = pages[0] if len(pages) == 1 else None
        if not value or len(str(item["value"]).strip()) > MAX_VALUE or len(str(item.get("label")).strip()) > MAX_LABEL:
            complete = False
        if not value or (label, value, page) in seen:
            continue
        seen.add((label, value, page))
        found = None if source is None else _numbers_in(value, source)
        out.append({"label": label, "value": value, "page": page, "found": found})
        if len(out) == MAX_ENTRIES:
            break
    return {"value": out, "complete": complete}
