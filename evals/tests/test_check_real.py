import json
import shutil
from pathlib import Path

from evals import check_real

TEMPLATE = Path(check_real.__file__).parent / "real_template"


def _dir(tmp_path: Path) -> Path:
    d = tmp_path / "real"
    shutil.copytree(TEMPLATE, d)
    (d / "real-inv-001.pdf").write_bytes(b"%PDF-1.4")
    return d


def test_template_with_pdf_is_valid(tmp_path):
    errors, warnings, counts = check_real.check(_dir(tmp_path))
    assert errors == [] and counts == {"invoice": 1} and warnings


def test_missing_manifest(tmp_path):
    assert check_real.check(tmp_path)[0]


def test_bad_truth_values_are_reported(tmp_path):
    d = _dir(tmp_path)
    t = json.loads((d / "real-inv-001.json").read_text())
    t.update(issue_date="15/01/2026", total="abc", bogus="x")
    (d / "real-inv-001.json").write_text(json.dumps(t))
    errors = " ".join(check_real.check(d)[0])
    assert "issue_date" in errors and "total" in errors and "bogus" in errors


def test_missing_pdf(tmp_path):
    d = _dir(tmp_path)
    (d / "real-inv-001.pdf").unlink()
    assert any("PDF" in e for e in check_real.check(d)[0])
