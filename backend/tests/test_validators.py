from datetime import date
from decimal import Decimal

import pytest

from app.pipeline.validators import parse_amount, parse_date, run_validators
from app.schemas.registry import ExtractedField as F


def f(v, ev=None, c=0.9):
    return F(value=v, confidence=c, evidence=ev)


def invoice(**over):
    d = {
        "vendor": f("Acme"),
        "invoice_number": f("INV-1"),
        "issue_date": f("2026-03-31", "31.03.2026"),
        "due_date": f("2026-04-30", "30.04.2026"),
        "currency": f("USD"),
        "subtotal": f(100),
        "tax": f(10),
        "total": f(110),
        "line_items": f([{"amount": f(60)}, {"amount": f(40)}]),
    }
    d.update(over)
    return d


def codes(issues):
    return [i.code for i in issues]


def test_parse_amount_formats():
    for s in ["1.234,56", "1,234.56", "$1 234.56", "1 234,56", "€1.234,56"]:
        assert parse_amount(s) == Decimal("1234.56")
    assert parse_amount(12.5) == Decimal("12.5")
    assert parse_amount(7) == Decimal("7")
    assert parse_amount(Decimal("3.10")) == Decimal("3.10")
    assert parse_amount("1,234,567") == Decimal("1234567")
    with pytest.raises(ValueError):
        parse_amount("abc")


def test_ambiguous_date_flagged():
    assert parse_date("03/04/2026") == (date(2026, 4, 3), True)
    assert parse_date("03/04/2026", day_first=False) == (date(2026, 3, 4), False)
    assert parse_date("31.12.2026") == (date(2026, 12, 31), False)
    assert parse_date("2026-03-04") == (date(2026, 3, 4), False)
    assert parse_date("05/05/2026")[1] is False
    with pytest.raises(ValueError):
        parse_date("nope")


def test_total_mismatch_flags_total_subtotal_tax():
    iss = run_validators("invoice", invoice(total=f(125)))
    m = [i for i in iss if i.code == "total_mismatch"]
    assert len(m) == 1 and set(m[0].fields) == {"subtotal", "tax", "total"}


def test_total_skipped_when_tax_missing():
    assert "total_mismatch" not in codes(run_validators("invoice", invoice(tax=f(None))))


def test_line_items_mismatch_flags_line_items_and_subtotal():
    li = f([{"amount": f(60)}, {"amount": f(30)}])
    iss = run_validators("invoice", invoice(line_items=li))
    m = [i for i in iss if i.code == "line_items_mismatch"]
    assert len(m) == 1 and m[0].fields == ["line_items", "subtotal"]


def test_missing_required_flags_field():
    iss = run_validators("invoice", invoice(vendor=f(None), invoice_number=f("")))
    assert sorted(i.fields[0] for i in iss if i.code == "missing_required") == ["invoice_number", "vendor"]


def test_due_before_issue_flagged():
    iss = run_validators("invoice", invoice(due_date=f("2026-03-01", "01.03.2026")))
    assert "date_order" in codes(iss)


def test_bad_currency_flagged():
    assert "bad_currency" in codes(run_validators("invoice", invoice(currency=f("ZZZ"))))


def test_bad_date_flagged():
    assert "bad_date" in codes(run_validators("invoice", invoice(issue_date=f("2026-13-45"))))
    assert "bad_date" in codes(run_validators("invoice", invoice(issue_date=f("1850-01-01"))))


def test_date_ambiguous_from_evidence():
    iss = run_validators("invoice", invoice(issue_date=f("2026-04-03", "03/04/2026")))
    assert "date_ambiguous" in codes(iss)


def test_bad_amount_never_raises():
    iss = run_validators("invoice", invoice(total=f("garbage")))
    assert any(i.code == "bad_amount" and i.fields == ["total"] for i in iss)
    assert "total_mismatch" not in codes(iss)


def test_none_everywhere_tolerated():
    from app.schemas.registry import parse_fields

    iss = run_validators("receipt", parse_fields("receipt", {}))
    assert set(codes(iss)) == {"missing_required"}


def test_clean_invoice_has_no_issues():
    assert run_validators("invoice", invoice()) == []
