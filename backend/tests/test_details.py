import json

import pytest

from app.pipeline.details import MAX_ENTRIES, numbers_left_out, parse_details


def entry(label="Order number", value="PO-7781", page=1):
    return {"label": label, "value": value, "page": page}


def entries(raw, pages, text):
    return parse_details(raw, False, pages, text)["value"]


def test_entries_are_kept_in_order_and_as_printed():
    out = entries([entry(), entry("Paid with", "Card ending 0000", 2)], [1, 2], None)
    assert out == [
        {"label": "Order number", "value": "PO-7781", "page": 1, "found": None},
        {"label": "Paid with", "value": "Card ending 0000", "page": 2, "found": None},
    ]


@pytest.mark.parametrize("raw", [None, "text", {}, 5, [None, 3, "x", [], {}, {"label": "a"}, entry(value="  "), entry(value=None)]])
def test_bad_entries_are_dropped_and_never_raise(raw):
    assert entries(raw, [1], "text") == []


def test_numbers_are_accepted_as_values_and_text_is_cleaned_for_the_database():
    out = entries([entry("Copies\x00", 3), entry("Note", "a\x00b\ud800\n c")], [1], None)
    assert [(e["label"], e["value"]) for e in out] == [("Copies", "3"), ("Note", "a b c")]
    json.dumps(out, ensure_ascii=False).encode("utf-8")


def test_repeats_are_dropped_and_sizes_are_bounded():
    assert len(entries([entry(), entry()], [1], None)) == 1
    out = entries([entry("L" * 999, f"{n} " + "v" * 9999) for n in range(500)], [1], None)
    assert len(out) == MAX_ENTRIES and len(out[0]["label"]) == 120 and len(out[0]["value"]) == 500


@pytest.mark.parametrize("page", [9, 0, None, "2", True, [1]])
def test_a_page_outside_the_document_is_not_trusted(page):
    assert entries([entry(page=page)], [3], None)[0]["page"] == 3
    assert entries([entry(page=page)], [3, 4], None)[0]["page"] is None


def test_a_number_that_is_not_in_the_text_is_marked():
    text = "Order number PO-7781\nThank you for your visit"
    good, wrong, words = entries([entry(), entry(value="PO-9999"), entry("Note", "Thank you")], [1], text)
    assert (good["found"], wrong["found"], words["found"]) == (True, False, True)


def test_the_last_entry_of_a_cut_reply_may_be_half_a_value():
    out = parse_details([entry(), entry("IBAN", "DE89 3704 00")], False, [1], "PO-7781 DE89 3704 0044", cut=True)
    assert [e["value"] for e in out["value"]] == ["PO-7781"] and out["complete"] is False


def test_short_numbers_and_added_labels_are_no_reason_for_doubt():
    text = "Tel. 042 111 222 333\nBatch B-0456"
    phone, row, other = entries([entry("Phone", "042-111-222-333"), entry("Row 1", "Row 1: B-0456"), entry("b", "B-04567")], [1], text)
    assert (phone["found"], row["found"], other["found"]) == (True, True, False)


@pytest.mark.parametrize("raw, left_out, complete", [
    ([entry()], False, True),
    ([], False, True),
    ([entry()], True, False),
    ([entry()], None, False),  # not answered, or the reply was cut
    ([entry()], "false", False),
    (None, False, False),
    ([entry(), "junk"], False, False),
    ([entry(value=" ")], False, False),
    ([entry(value="v" * 501)], False, False),
    ([entry(label="l" * 121)], False, False),
    ([entry(value=f"PO-{n}") for n in range(39)], False, True),
    ([entry(value=f"PO-{n}") for n in range(40)], False, False),  # the limit of the prompt
])
def test_the_list_says_when_something_may_be_missing(raw, left_out, complete):
    assert parse_details(raw, left_out, [1], None)["complete"] is complete


@pytest.mark.parametrize("source, missing", [
    ("Total 1,250.00\nPO-7781\nPage 1", False),  # in a quote and in a detail; short numbers are ignored
    ("Total 1,250.00\nPO-7781\nTax ID 991234", True),
    ("", False),
    ("Rice 1,350.00", True),
])
def test_a_printed_number_that_is_nowhere_in_the_reply_is_noticed(source, missing):
    reply = {"total": {"value": 1250.0, "evidence": "Total 1,250.00"}, "other_details": [entry()]}
    assert numbers_left_out(reply, source) is missing


def test_neighbouring_values_are_not_read_as_one_number():
    assert numbers_left_out({"quantity": 12, "amount": 350}, "12\n350") is False


@pytest.mark.parametrize("printed, value", [
    ("1,250.00", 1250.0), ("1.250,00", 1250.0), ("1'250.00", 1250.0), ("1,25,000", 125000.0), ("12,50,000.00", 1250000.0),
    ("12,50", 12.5), ("March 12,2026", "2026-03-12"),
])
def test_the_same_number_written_differently_is_not_missing(printed, value):
    assert numbers_left_out({"value": value, "evidence": None}, printed) is False
