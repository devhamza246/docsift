import json
import random
import re
from datetime import date
from decimal import Decimal

import pytest

from app.pipeline.text import extract_pages
from app.schemas.registry import FIELD_KINDS, SCHEMAS
from evals.generator import truth as truth_mod
from evals.generator.__main__ import main
from evals.generator.render import render_pdf
from evals.generator.scan import to_scan
from evals.generator.templates import TEMPLATES, fmt_number
from evals.generator.truth import random_truth

TYPES = ["invoice", "receipt", "agreement"]
AMOUNT_RE = re.compile(r"^\d+\.\d{2}$")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " "))


def _text(pdf: bytes) -> str:
    return _norm(" ".join(p.text for p in extract_pages(pdf)))


def _tpl(doc_type, name):
    return next(t for t in TEMPLATES[doc_type] if t.name == name)


def _truth_for(doc_type, tpl, seed):
    return random_truth(doc_type, random.Random(seed), currency=tpl.currency)


def test_truth_is_internally_consistent():
    for seed in range(50):
        for doc_type in TYPES:
            t = random_truth(doc_type, random.Random(seed))
            SCHEMAS[doc_type].model_validate(t)
            if doc_type == "agreement":
                assert isinstance(t["parties"], list) and len(t["parties"]) == 2
                continue
            items = t["line_items"]
            assert items
            for li in items:
                assert set(li) == {"description", "quantity", "unit_price", "amount"}
                assert AMOUNT_RE.match(li["amount"])
                assert isinstance(li["quantity"], (int, str))
            subtotal, tax, total = (Decimal(t[k]) for k in ("subtotal", "tax", "total"))
            assert sum(Decimal(li["amount"]) for li in items) == subtotal
            assert subtotal + tax == total
            assert all(isinstance(t[k], str) and AMOUNT_RE.match(t[k]) for k in ("subtotal", "tax", "total"))
            if doc_type == "invoice" and t["due_date"]:
                assert date.fromisoformat(t["due_date"]) >= date.fromisoformat(t["issue_date"])


def test_truth_keys_equal_registry_field_names():
    for doc_type in TYPES:
        for seed in range(10):
            t = random_truth(doc_type, random.Random(seed))
            assert set(t) == set(FIELD_KINDS[doc_type])
            json.dumps(t)  # JSON-serialisable (no Decimal/date objects)


def test_dates_in_truth_are_valid_iso():
    for doc_type in TYPES:
        for seed in range(30):
            t = random_truth(doc_type, random.Random(seed))
            for name, kind in FIELD_KINDS[doc_type].items():
                if kind == "date" and t[name] is not None:
                    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", t[name])
                    assert date.fromisoformat(t[name]).isoformat() == t[name]


def test_no_real_looking_pii():
    allowed = set(truth_mod.VENDORS) | set(truth_mod.CUSTOMERS) | set(truth_mod.MERCHANTS)
    for doc_type in TYPES:
        for seed in range(30):
            t = random_truth(doc_type, random.Random(seed))
            names = t["parties"] if doc_type == "agreement" else [t.get("vendor") or t.get("merchant"), t.get("customer")]
            for n in names:
                if n is not None:
                    assert n in allowed
    for tpl in (t for ts in TEMPLATES.values() for t in ts):
        doc_type = tpl.doc_type
        pdf = render_pdf(doc_type, _truth_for(doc_type, tpl, 3), tpl.name, random.Random(3))
        assert "@" not in _text(pdf) and "http" not in _text(pdf)


def test_at_least_four_templates_per_type_that_differ():
    for doc_type in TYPES:
        ts = TEMPLATES[doc_type]
        assert len(ts) >= 4
        assert len({t.name for t in ts}) == len(ts)
        assert len({(t.font, t.header, t.numfmt, t.datefmt, t.currency) for t in ts}) == len(ts)
    assert {t.font for ts in TEMPLATES.values() for t in ts} == {"Helvetica", "Times", "Courier"}
    assert {t.currency for ts in TEMPLATES.values() for t in ts} == {"USD", "EUR", "GBP", "CHF", "CAD"}
    assert {t.numfmt for ts in TEMPLATES.values() for t in ts} == {"us", "eu", "ch", "space"}


def test_every_template_renders_without_error_for_20_seeds():
    for doc_type, tpls in TEMPLATES.items():
        for tpl in tpls:
            for seed in range(20):
                pdf = render_pdf(doc_type, _truth_for(doc_type, tpl, seed), tpl.name, random.Random(seed))
                assert pdf.startswith(b"%PDF")
                assert extract_pages(pdf)


def test_text_pdf_contains_truth_total():
    for doc_type, tpls in TEMPLATES.items():
        key = "total_fees" if doc_type == "agreement" else "total"
        for tpl in tpls:
            for seed in range(8):
                t = _truth_for(doc_type, tpl, seed)
                if t[key] is None:
                    continue
                text = _text(render_pdf(doc_type, t, tpl.name, random.Random(seed)))
                assert fmt_number(t[key], tpl.numfmt) in text, (tpl.name, seed)


def test_same_seed_same_output(tmp_path):
    for doc_type, tpls in TEMPLATES.items():
        for tpl in tpls:
            a = render_pdf(doc_type, _truth_for(doc_type, tpl, 5), tpl.name, random.Random(5))
            b = render_pdf(doc_type, _truth_for(doc_type, tpl, 5), tpl.name, random.Random(5))
            assert a == b
    pdf = render_pdf("invoice", _truth_for("invoice", TEMPLATES["invoice"][0], 1), TEMPLATES["invoice"][0].name, random.Random(1))
    assert to_scan(pdf, random.Random(9)) == to_scan(pdf, random.Random(9))
    main(["--seed", "7", "--out", str(tmp_path / "a")])
    main(["--seed", "7", "--out", str(tmp_path / "b")])
    names = sorted(p.name for p in (tmp_path / "a").iterdir())
    assert names == sorted(p.name for p in (tmp_path / "b").iterdir())
    for n in names:
        assert (tmp_path / "a" / n).read_bytes() == (tmp_path / "b" / n).read_bytes()


def test_scan_has_no_text_layer():
    for doc_type in TYPES:
        tpl = TEMPLATES[doc_type][0]
        pdf = render_pdf(doc_type, _truth_for(doc_type, tpl, 2), tpl.name, random.Random(2))
        assert any(p.text for p in extract_pages(pdf))
        scan = to_scan(pdf, random.Random(2))
        pages = extract_pages(scan)
        assert pages and all(p.is_scanned and p.text == "" for p in pages)
        assert len(scan) <= 250_000


def test_cli_writes_the_documents_with_expected_split(tmp_path):
    out = tmp_path / "ds"
    out.mkdir()
    (out / "keep.txt").write_text("not ours")
    main(["--seed", "7", "--out", str(out)])
    assert (out / "keep.txt").read_text() == "not ours"
    manifest = json.loads((out / "manifest.json").read_text())
    manifest, extras = manifest[:40], manifest[40:]
    assert [(r["id"], r["scanned"]) for r in extras] == [("inv-101", False), ("rcpt-101", True), ("agr-101", False)]
    ids = [r["id"] for r in manifest]
    assert ids == sorted(ids)
    by_type = {t: [r for r in manifest if r["type"] == t] for t in TYPES}
    assert [len(by_type[t]) for t in TYPES] == [14, 13, 13]
    assert ids[0].startswith("agr-") and "inv-001" in ids and "rcpt-001" in ids
    assert [r["scanned"] for r in manifest] == [(i + 1) % 4 == 0 for i in range(40)]
    assert sum(r["scanned"] for r in manifest) == 10
    assert len(list(out.glob("*.pdf"))) == 43 and len(list(out.glob("*.json"))) == 44
    for r in manifest + extras:
        assert set(r) == {"id", "type", "source", "scanned", "template", "file", "truth"}
        assert r["source"] == "synthetic" and r["file"] == f"{r['id']}.pdf" and r["truth"] == f"{r['id']}.json"
        assert r["template"] in {t.name for t in TEMPLATES[r["type"]]}
        pdf = (out / r["file"]).read_bytes()
        truth = json.loads((out / r["truth"]).read_text())
        assert set(truth) == set(FIELD_KINDS[r["type"]]) | ({"other_details"} if r in extras else set())
        assert all(p.is_scanned for p in extract_pages(pdf)) == r["scanned"]
        if r["scanned"]:
            assert len(pdf) <= 250_000
    assert sum(p.stat().st_size for p in out.iterdir()) < 6_000_000
    assert not (out / "real").exists()


def test_extras_print_every_adjustment_and_detail_and_add_up():
    tpl = TEMPLATES["invoice"][0]
    adjustments = [("discount", "Coupon", "20.00"), ("discount", "Member", "5.00"), ("fees", "Shipping", "7.50")]
    base = _truth_for("invoice", tpl, 4)
    t = truth_mod.with_extras(base, adjustments, [("Purchase order", "PO-1")])
    assert (t["discount"], t["fees"]) == ("25.00", "7.50")
    assert Decimal(t["total"]) == Decimal(base["total"]) - Decimal("17.50")
    text = _text(render_pdf("invoice", t, tpl.name, random.Random(4), adjustments))
    for printed in ("Coupon", "-20.00", "Member", "-5.00", "Shipping", "7.50", "Purchase order: PO-1", fmt_number(t["total"], tpl.numfmt)):
        assert printed in text
