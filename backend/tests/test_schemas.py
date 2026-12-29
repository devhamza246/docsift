import pytest
from pydantic import ValidationError

from app.schemas.registry import FIELD_KINDS, REQUIRED, SCHEMAS, ExtractedField, parse_fields, positive, tool_schema

TYPES = ["invoice", "receipt", "agreement"]


@pytest.mark.parametrize("t", TYPES)
def test_required_subset_of_fields(t):
    assert REQUIRED[t] <= set(SCHEMAS[t].model_fields)


def test_required_values():
    assert REQUIRED["invoice"] == {"vendor", "invoice_number", "issue_date", "currency", "total"}
    assert REQUIRED["receipt"] == {"merchant", "date", "currency", "total"}
    assert REQUIRED["agreement"] == {"parties", "effective_date", "governing_law"}


def test_tool_schema_wraps_every_field():
    s = tool_schema("invoice")
    assert s["type"] == "object"
    assert set(s["properties"]) == set(SCHEMAS["invoice"].model_fields) | {"other_details", "details_left_out"}
    assert "$ref" not in str(s) and "$defs" not in s
    for name, prop in s["properties"].items():
        if name in ("other_details", "details_left_out"):
            continue
        if name == "line_items":
            assert prop["type"] == "array"
            item = prop["items"]
            assert set(item["properties"]) == {"description", "quantity", "unit_price", "amount"}
            for cell in item["properties"].values():
                assert set(cell["required"]) == {"value", "confidence", "evidence"}
            continue
        assert set(prop["required"]) == {"value", "confidence", "evidence"}
    assert "YYYY-MM-DD" in s["properties"]["issue_date"]["properties"]["value"]["description"]


@pytest.mark.parametrize("t", TYPES)
def test_field_kinds_cover_every_field(t):
    assert set(FIELD_KINDS[t]) == set(SCHEMAS[t].model_fields)


def test_field_kinds_values():
    assert FIELD_KINDS["invoice"]["line_items"] == "line_items"
    assert FIELD_KINDS["receipt"]["line_items"] == "line_items"
    assert FIELD_KINDS["agreement"]["parties"] == "list_str"
    assert FIELD_KINDS["agreement"]["auto_renew"] == "bool"
    assert FIELD_KINDS["agreement"]["total_fees"] == "amount"
    for f in ("subtotal", "tax", "total"):
        assert FIELD_KINDS["invoice"][f] == "amount"
    assert FIELD_KINDS["invoice"]["issue_date"] == "date"
    assert FIELD_KINDS["invoice"]["currency"] == "currency"
    assert FIELD_KINDS["receipt"]["date"] == "date"


def test_parse_fields_rejects_confidence_out_of_range():
    with pytest.raises(ValidationError):
        parse_fields("invoice", {"vendor": {"value": "A", "confidence": 1.4, "evidence": "A"}})


def test_parse_fields_missing_field_is_null():
    out = parse_fields("invoice", {"vendor": {"value": "A", "confidence": 0.9, "evidence": "A"}})
    assert out["due_date"] == ExtractedField(value=None, confidence=0, evidence=None)
    assert out["vendor"].value == "A"
    assert set(out) == set(SCHEMAS["invoice"].model_fields)


def test_parse_fields_line_items():
    row = {k: {"value": v, "confidence": 0.8, "evidence": "x"} for k, v in
           {"description": "w", "quantity": 1, "unit_price": 2, "amount": 2}.items()}
    out = parse_fields("invoice", {"line_items": [row]})
    assert out["line_items"].confidence == 0.8
    assert out["line_items"].value[0]["amount"].value == 2


def test_agreement_fields_carry_canonical_descriptions():
    props = tool_schema("agreement")["properties"]
    for name in ("parties", "effective_date", "term", "auto_renew", "payment_terms",
                 "termination_notice", "governing_law", "total_fees"):
        assert props[name]["properties"]["value"].get("description"), name
    assert "36 months" in props["term"]["properties"]["value"]["description"]
    assert "90 days" in props["termination_notice"]["properties"]["value"]["description"]
    assert "laws of" in props["governing_law"]["properties"]["value"]["description"]


def test_extract_prompt_demands_canonical_short_form_and_nested_shape():
    from app.pipeline.prompts import EXTRACT_SYSTEM

    assert "canonical short form as described for the field" in EXTRACT_SYSTEM
    assert "put the full surrounding wording in evidence, not in value" in EXTRACT_SYSTEM
    assert "never flatten into separate keys" in EXTRACT_SYSTEM


def test_empty_cells_do_not_lower_the_confidence_of_the_items():
    empty = {"value": None, "confidence": 0, "evidence": None}
    row = {"description": {"value": "Widget", "confidence": 0.9, "evidence": "Widget 5"}, "quantity": empty,
           "unit_price": empty, "amount": {"value": 5, "confidence": 0.8, "evidence": "Widget 5"}}
    assert parse_fields("invoice", {"line_items": [row]})["line_items"].confidence == 0.8
    assert parse_fields("invoice", {"line_items": [dict.fromkeys(row, empty)]})["line_items"].confidence == 0


@pytest.mark.parametrize("t", TYPES)
def test_every_type_asks_for_the_other_details_last(t):
    s = tool_schema(t)
    assert list(s["properties"])[-2:] == ["other_details", "details_left_out"]
    assert {"other_details", "details_left_out"} <= set(s["required"])
    entry = s["properties"]["other_details"]["items"]
    assert set(entry["required"]) == set(entry["properties"]) == {"label", "value", "page"}


@pytest.mark.parametrize("t", ["invoice", "receipt"])
def test_bills_have_a_discount_and_fees(t):
    assert FIELD_KINDS[t]["discount"] == FIELD_KINDS[t]["fees"] == "amount_sum"
    assert not {"discount", "fees"} & REQUIRED[t]


def test_a_discount_printed_as_a_negative_number_is_stored_positive():
    out = parse_fields("receipt", {"discount": {"value": -25.0, "confidence": 0.9, "evidence": "Discount -25.00"}})
    assert out["discount"].value == 25.0
    assert positive("-25.00") == positive("25.00") == "25.00" and positive(None) is None


def test_a_reviewer_may_type_the_discount_with_a_minus_sign():
    from app.api.review import coerce

    assert coerce("receipt", "discount", "amount_sum", "-25.00") == coerce("receipt", "discount", "amount_sum", "25.00")
    assert coerce("receipt", "discount", "amount_sum", "") is None
