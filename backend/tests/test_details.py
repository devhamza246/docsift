import json

import pytest

from app.pipeline.details import MAX_ENTRIES, parse_details


def entry(label="Order number", value="PO-7781", page=1):
    return {"label": label, "value": value, "page": page}


def test_entries_are_kept_in_order_and_as_printed():
    out = parse_details([entry(), entry("Paid with", "Card ending 0000", 2)], [1, 2], None)
    assert out == [
        {"label": "Order number", "value": "PO-7781", "page": 1, "found": None},
        {"label": "Paid with", "value": "Card ending 0000", "page": 2, "found": None},
    ]


@pytest.mark.parametrize("raw", [None, "text", {}, 5, [None, 3, "x", [], {}, {"label": "a"}, entry(value="  "), entry(value=None)]])
def test_bad_entries_are_dropped_and_never_raise(raw):
    assert parse_details(raw, [1], "text") == []


def test_numbers_are_accepted_as_values_and_text_is_cleaned_for_the_database():
    out = parse_details([entry("Copies\x00", 3), entry("Note", "a\x00b\ud800\n c")], [1], None)
    assert [(e["label"], e["value"]) for e in out] == [("Copies", "3"), ("Note", "a b c")]
    json.dumps(out, ensure_ascii=False).encode("utf-8")


def test_repeats_are_dropped_and_sizes_are_bounded():
    assert len(parse_details([entry(), entry()], [1], None)) == 1
    out = parse_details([entry("L" * 999, f"{n} " + "v" * 9999) for n in range(500)], [1], None)
    assert len(out) == MAX_ENTRIES and len(out[0]["label"]) == 120 and len(out[0]["value"]) == 500


@pytest.mark.parametrize("page", [9, 0, None, "2", True, [1]])
def test_a_page_outside_the_document_is_not_trusted(page):
    assert parse_details([entry(page=page)], [3], None)[0]["page"] == 3
    assert parse_details([entry(page=page)], [3, 4], None)[0]["page"] is None


def test_a_number_that_is_not_in_the_text_is_marked():
    text = "Order number PO-7781\nThank you for your visit"
    good, wrong, words = parse_details([entry(), entry(value="PO-9999"), entry("Note", "Thank you")], [1], text)
    assert (good["found"], wrong["found"], words["found"]) == (True, False, True)
