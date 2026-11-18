import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from rapidfuzz import fuzz

from app.config import get_settings
from app.llm.client import LLMResult, RecordingClient, TextBlock
from app.pipeline.text import extract_pages
from app.pipeline.validators import DATE_PATTERNS, parse_amount, parse_date
from app.schemas.registry import FIELD_KINDS
from evals import report, run
from evals.metrics import FieldScore, summarize

DATASET = Path(run.DATASET_DIR)
_TOKEN = re.compile(r"\d[\d.,'   ]*\d|\d")


# --- oracle: answers from the truth, quoting text that really appears in the PDF ----------------


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).casefold()).strip()


def _line_with_amount(lines: list[str], value, start: int = 0, stop: int | None = None) -> int | None:
    want = Decimal(str(value))
    for i in range(start, len(lines) if stop is None else min(stop, len(lines))):
        for tok in _TOKEN.findall(lines[i]):
            try:
                if abs(parse_amount(tok) - want) <= Decimal("0.005"):
                    return i
            except Exception:
                continue
    return None


def _line_with_date(lines: list[str], iso: str) -> int | None:
    from datetime import date

    want = date.fromisoformat(iso)
    for i, line in enumerate(lines):
        for rx in DATE_PATTERNS:
            for m in rx.finditer(line):
                for day_first in (None, True, False):
                    try:
                        if parse_date(m[0], day_first=day_first)[0] == want:
                            return i
                    except Exception:
                        continue
    return None


def _line_with_text(lines: list[str], text: str) -> int | None:
    t = _norm(text)
    for i, line in enumerate(lines):
        if t in _norm(line):
            return i
    return None


def _field_evidence(kind: str, name: str, value, lines: list[str]) -> str | None:
    if kind == "amount":
        i = _line_with_amount(lines, value)
    elif kind == "date":
        i = _line_with_date(lines, value)
    elif kind == "currency":
        i = next((k for k, line in enumerate(lines) if re.search(rf"\b{value}\b", line)), None)
    elif kind == "bool":
        i = _line_with_text(lines, "renew")
    elif kind == "list_str":
        idx = [_line_with_text(lines, p) for p in value]
        found = sorted({k for k in idx if k is not None})
        return " ".join(lines[k] for k in found) or None
    else:
        i = _line_with_text(lines, str(value))
    return lines[i] if i is not None else None


def _row_evidence(row: dict, lines: list[str]) -> str | None:
    desc = _norm(row["description"])
    best = max(range(len(lines)), key=lambda k: fuzz.partial_ratio(desc, _norm(lines[k])))
    end = _line_with_amount(lines, row["amount"], best, best + 8)
    return " ".join(lines[best : (end if end is not None else best) + 1])


class OracleClient:
    """Answers classify and extract calls from the labelled truth. Never touches the network."""

    def __init__(self, docs: list[tuple[str, dict, bytes]]):
        self.docs = []
        for doc_type, truth, pdf in docs:
            pages = extract_pages(pdf)
            lines = [ln.strip() for p in pages for ln in p.text.splitlines() if ln.strip()]
            self.docs.append((_norm(pages[0].text)[:200], doc_type, truth, lines))

    def _find(self, content):
        text = _norm(" ".join(b.text for b in content if isinstance(b, TextBlock)))
        for key, doc_type, truth, lines in self.docs:
            if key in text:
                return doc_type, truth, lines
        raise AssertionError("oracle does not know this document")

    def complete(self, *, model, system, content, tool, stage):
        doc_type, truth, lines = self._find(content)
        if stage == "classify":
            data = {"type": doc_type, "reason": "oracle"}
        else:
            data = {}
            for name, kind in FIELD_KINDS[doc_type].items():
                value = truth.get(name)
                if value is None:
                    data[name] = {"value": None, "confidence": 0, "evidence": None}
                elif kind == "line_items":
                    data[name] = [
                        {c: {"value": v, "confidence": 0.95, "evidence": _row_evidence(row, lines)} for c, v in row.items()}
                        for row in value
                    ]
                else:
                    data[name] = {"value": value, "confidence": 0.95, "evidence": _field_evidence(kind, name, value, lines)}
        return LLMResult(data=data, input_tokens=1000 + len(lines), output_tokens=300, latency_ms=11)


def _text_docs():
    manifest = json.loads((DATASET / "manifest.json").read_text())
    picked = {}
    for e in manifest:
        if not e["scanned"] and e["type"] not in picked:
            picked[e["type"]] = e
    assert len(picked) == 3
    return list(picked.values())


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    """Recordings made by an oracle for one text document per type, through the real pipeline."""
    base = tmp_path_factory.mktemp("oracle")
    entries = _text_docs()
    docs = [
        (e["type"], json.loads((DATASET / e["truth"]).read_text()), (DATASET / e["file"]).read_bytes()) for e in entries
    ]
    rec = base / "recordings"
    result = run.run_eval(
        mode="live", recordings_dir=rec, out=base / "live.json", ids={e["id"] for e in entries},
        client=RecordingClient(OracleClient(docs), rec), log=lambda *_: None,
    )
    return {"dir": rec, "ids": {e["id"] for e in entries}, "live": result}


def _replay(recorded, out, **kw):
    return run.run_eval(
        mode="replay", recordings_dir=recorded["dir"], out=out, ids=recorded["ids"], log=lambda *_: None, **kw
    )


def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network client constructed")

    monkeypatch.setattr(run, "AnthropicClient", boom)
    monkeypatch.setattr("app.llm.client.AnthropicClient", boom)


def test_run_replay_mode_is_deterministic_and_costs_nothing(recorded, tmp_path, monkeypatch):
    _no_network(monkeypatch)
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    _replay(recorded, a)
    _replay(recorded, b)
    assert a.read_bytes() == b.read_bytes()
    data = json.loads(a.read_text())
    assert data["mode"] == "replay" and "timestamp" not in data
    assert len(data["documents"]) == 3
    assert data["database"] == "docsift_eval"


def test_oracle_replay_scores_text_documents_perfectly(recorded, tmp_path):
    data = _replay(recorded, tmp_path / "r.json")
    fields = [FieldScore.from_dict(f) for d in data["documents"] for f in d["fields"]]
    s = summarize(fields)
    wrong = [(d["id"], f["name"], f["expected"], f["actual"]) for d in data["documents"] for f in d["fields"] if not f["correct"]]
    assert wrong == []
    assert s["accuracy"] == 1.0
    for d in data["documents"]:
        assert d["type_pred"] == d["type_expected"]
        assert d["line_item_f1"] in (1.0, None)
        assert d["path"] == "text" and d["status"] in ("saved", "needs_review")
        assert d["input_tokens"] > 0 and Decimal(d["cost_usd"]) > 0 and d["latency_ms"] == 22
    # the live run that made the recordings recorded the same scores
    assert [d["fields"] for d in recorded["live"]["documents"]] == [d["fields"] for d in data["documents"]]
    assert "timestamp" in recorded["live"]


def test_oracle_output_is_accepted_without_review(recorded, tmp_path):
    data = _replay(recorded, tmp_path / "r.json")
    assert all(d["status"] == "saved" and not d["escalated"] for d in data["documents"])
    s = summarize(FieldScore.from_dict(f) for d in data["documents"] for f in d["fields"])
    assert s["auto_accepted_precision"] == 1.0 and s["coverage"] == 1.0


def test_missing_recording_is_reported_not_a_crash(recorded, tmp_path):
    data = run.run_eval(
        mode="replay", recordings_dir=tmp_path / "empty", out=tmp_path / "m.json", ids=recorded["ids"],
        log=lambda *_: None,
    )
    assert len(data["documents"]) == 3
    for d in data["documents"]:
        assert d["status"] == "failed" and "no recording" in d["error"]
        assert not any(f["correct"] for f in d["fields"])
    assert data["missing_recordings"] == 3


def test_live_mode_without_key_exits_2(monkeypatch, capsys, tmp_path):
    _no_network(monkeypatch)
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "")
    with pytest.raises(SystemExit) as exc:
        run.main(["--mode", "live", "--out", str(tmp_path / "x.json")])
    assert exc.value.code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_max_usd_aborts_the_run(recorded, tmp_path):
    docs = [
        (e["type"], json.loads((DATASET / e["truth"]).read_text()), (DATASET / e["file"]).read_bytes()) for e in _text_docs()
    ]
    out = tmp_path / "capped.json"
    data = run.run_eval(
        mode="live", recordings_dir=tmp_path / "rec", out=out, ids=recorded["ids"], max_usd=0.000001,
        client=OracleClient(docs), log=lambda *_: None,
    )
    assert data["aborted"] is True and "max-usd" in data["abort_reason"]
    assert len(data["documents"]) == 1 and len(data["not_run"]) == 2
    assert json.loads(out.read_text())["aborted"] is True


def test_runner_never_uses_the_app_database(recorded, tmp_path, monkeypatch):
    assert run.eval_database_url().database == "docsift_eval"
    app_url = get_settings().database_url
    assert make_db(app_url) != "docsift_eval"
    monkeypatch.setattr(get_settings(), "database_url", re.sub(r"/[^/]+$", "/docsift_eval", app_url))
    with pytest.raises(RuntimeError, match="app database"):
        run.eval_database_url()


def make_db(url: str) -> str:
    from sqlalchemy.engine import make_url

    return make_url(url).database


def test_spend_cap_override_is_restored(recorded, tmp_path):
    before = get_settings().daily_spend_cap_usd
    _replay(recorded, tmp_path / "r.json")
    assert get_settings().daily_spend_cap_usd == before


# --- report -----------------------------------------------------------------------------------


def _fd(name, correct, **kw):
    base = dict(name=name, kind="str", expected="x", actual="x" if correct else "y", correct=correct,
                accepted=correct, confidence=0.9, flags=[], review=not correct)
    base.update(kw)
    return base


def _doc(doc_id, source, correct, path="text"):
    return {
        "id": doc_id, "type_expected": "invoice", "type_pred": "invoice", "source": source, "status": "saved",
        "escalated": False, "model": "m", "path": path, "fields": [_fd("vendor", True), _fd("total", correct)],
        "line_item_f1": 1.0, "cost_usd": "0.002000", "latency_ms": 1200, "input_tokens": 10, "output_tokens": 5,
    }


def test_report_has_synthetic_and_real_columns():
    results = {"mode": "replay", "review_threshold": 0.8, "documents": [
        _doc("inv-001", "synthetic", True), _doc("inv-002", "synthetic", False, "vision")]}
    md = report.render(results)
    assert "Synthetic" in md and "Real" in md
    assert "n/a" in md  # no real documents yet
    assert "Review-adjusted" in md and "not blended" in md.lower()
    results["documents"].append(_doc("real-001", "real", True))
    md = report.render(results)
    headline = md.split("## ")[1]
    assert "100.0%" in md and "75.0%" in md  # synthetic 3/4 and real 2/2 are separate numbers
    assert "Worst documents" in md and "inv-002" in md and "total" in md
    assert "vision" in md and "text" in md


def test_report_handles_partial_results_and_errors():
    results = {"mode": "live", "aborted": True, "abort_reason": "max-usd", "not_run": ["x"], "review_threshold": 0.8,
               "documents": [dict(_doc("inv-001", "synthetic", True), status="failed", error="no recording for key abc")]}
    md = report.render(results)
    assert "PARTIAL" in md and "no recording" in md
    assert report.render({"mode": "replay", "documents": []})
