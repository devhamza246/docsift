"""Grouping the pages of a file into documents (no model, no database)."""

import pytest

from app.pipeline.sorting import Group, PageAnswer, group_pages, parse_answer


def _groups(*answers):
    return [(g.type, g.pages) for g in group_pages([PageAnswer(*a) for a in answers])]


def test_two_receipts_behind_a_form_are_two_documents():
    assert _groups((1, "other", False), (2, "invoice", False), (3, "receipt", False), (4, "receipt", False)) == [
        ("invoice", [2]), ("receipt", [3]), ("receipt", [4]),
    ]


def test_continued_pages_stay_in_one_document():
    assert _groups((1, "agreement", False), (2, "agreement", True), (3, "agreement", True)) == [("agreement", [1, 2, 3])]


def test_terms_behind_an_invoice_belong_to_it():
    assert _groups((1, "invoice", False), (2, "other", True)) == [("invoice", [1, 2])]


def test_an_unsupported_page_that_continues_an_unsupported_page_is_skipped():
    assert _groups((1, "invoice", False), (2, "other", False), (3, "other", True)) == [("invoice", [1])]


def test_a_document_continues_after_an_unrelated_page():
    assert _groups((1, "invoice", False), (2, "other", False), (3, "invoice", True)) == [("invoice", [1, 3])]


def test_a_page_of_another_type_starts_a_new_document_even_if_it_claims_to_continue():
    assert _groups((1, "invoice", False), (2, "receipt", True)) == [("invoice", [1]), ("receipt", [2])]


def test_a_first_page_that_claims_to_continue_starts_a_document():
    assert _groups((2, "receipt", True)) == [("receipt", [2])]


def test_a_blank_page_does_not_split_a_document():
    assert _groups((1, "invoice", False), (2, "blank", False), (3, "other", True)) == [("invoice", [1, 3])]


def test_no_supported_page_gives_no_documents():
    assert _groups((1, "other", False), (2, "blank", False)) == []


def test_answer_is_put_in_page_order():
    data = {"pages": [{"page": 4, "type": "receipt", "continues": False}, {"page": 2, "type": "other", "continues": False}]}
    assert parse_answer(data, [2, 4]) == [PageAnswer(2, "other", False), PageAnswer(4, "receipt", False)]


OK = {"page": 1, "type": "invoice", "continues": False}


@pytest.mark.parametrize("data", [
    None, {}, {"pages": "x"}, {"pages": []}, {"pages": ["x", "y"]},
    {"pages": [OK]},  # page 2 missing
    {"pages": [OK, OK]},  # repeated
    {"pages": [OK, {**OK, "page": 3}]},  # not in the file
    {"pages": [OK, {**OK, "page": 2}, {**OK, "page": 3}]},
    {"pages": [OK, {**OK, "page": 2, "type": "poem"}]},
    {"pages": [OK, {**OK, "page": 2, "type": ["invoice"]}]},
    {"pages": [OK, {**OK, "page": 2, "continues": "yes"}]},
    {"pages": [{**OK, "page": True}, {**OK, "page": 2}]},
])
def test_an_answer_that_does_not_cover_the_pages_exactly_is_refused(data):
    with pytest.raises(ValueError):
        parse_answer(data, [1, 2])


def test_group_is_plain_data():
    assert Group("invoice", [1]) == Group("invoice", [1])
