"""Which pages of a file belong together, and which of them can be read.

The model says what each page is; the grouping is plain code, so it can be tested without a model.
Page numbers start at 1.
"""

from dataclasses import dataclass
from typing import Any

from app.llm.client import ToolSpec
from app.models import DOCUMENT_TYPES
from app.schemas.types import DocType

PAGE_TYPES = (*DOCUMENT_TYPES, "other", "blank")

SORT_TOOL = ToolSpec(
    name="sort_pages",
    schema={
        "type": "object",
        "properties": {
            "pages": {
                "type": "array",
                "description": "One entry for every page shown, in page order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "page": {"type": "integer", "description": "The page number as shown."},
                        "type": {"type": "string", "enum": list(PAGE_TYPES)},
                        "continues": {
                            "type": "boolean",
                            "description": "True only if this page is a further page of the same document as an earlier page.",
                        },
                    },
                    "required": ["page", "type", "continues"],
                },
            },
        },
        "required": ["pages"],
    },
)


@dataclass(frozen=True)
class PageAnswer:
    page: int
    type: str
    continues: bool


@dataclass
class Group:
    """One document inside a file."""

    type: DocType
    pages: list[int]


def parse_answer(data: Any, expected: list[int]) -> list[PageAnswer]:
    """The model's answer in page order. Raises ValueError unless it covers each expected page exactly once."""
    entries = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("no list of pages")
    answers = []
    for e in entries:
        page, kind, continues = e.get("page"), e.get("type"), e.get("continues")
        if type(page) is not int or type(continues) is not bool or kind not in PAGE_TYPES:
            raise ValueError("malformed page entry")
        answers.append(PageAnswer(page, kind, continues))
    answers.sort(key=lambda a: a.page)
    if [a.page for a in answers] != sorted(expected):
        raise ValueError("pages do not match the file")
    return answers


def group_pages(answers: list[PageAnswer]) -> list[Group]:
    """The documents in a file. Pages in no group are skipped."""
    groups: list[Group] = []
    before: Group | None = None  # the document on the last page that was not blank
    for a in answers:
        if a.type == "blank":
            continue
        group = None
        if a.type == "other":
            if a.continues:  # terms on the back of an invoice
                group = before
        elif a.continues:
            group = next((g for g in reversed(groups) if g.type == a.type), None)
        if group is not None:
            group.pages.append(a.page)
        elif a.type != "other":
            group = Group(a.type, [a.page])
            groups.append(group)
        before = group
    return groups
