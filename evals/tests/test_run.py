import copy
import hashlib
import json
import re
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from rapidfuzz import fuzz

from app.config import get_settings
from app.llm.client import ImageBlock, LLMError, LLMResult, RecordingClient, TextBlock, ToolSpec
from app.pipeline.text import extract_pages, render_page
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


def _plain_evidence(value) -> str:
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _row_evidence(row: dict, lines: list[str] | None) -> str | None:
    if lines is None:
        return " ".join(str(v) for v in row.values())
    desc = _norm(row["description"])
    best = max(range(len(lines)), key=lambda k: fuzz.partial_ratio(desc, _norm(lines[k])))
    end = _line_with_amount(lines, row["amount"], best, best + 8)
    return " ".join(lines[best : (end if end is not None else best) + 1])


class OracleClient:
    """Answers classify and extract calls from the labelled truth. Never touches the network."""

    def __init__(self, docs: list[tuple[str, dict, bytes]]):
        self.docs = []
        self.images: dict[str, tuple] = {}
        for doc_type, truth, pdf in docs:
            pages = extract_pages(pdf)
            if pages[0].is_scanned:  # vision: recognise the document by the images it will be sent
                entry = (None, doc_type, truth, None)
                for i in range(len(pages)):
                    for dpi in (80, None):
                        png = render_page(pdf, i, dpi=dpi) if dpi else render_page(pdf, i)
                        self.images[hashlib.sha256(png).hexdigest()] = entry
                continue
            lines = [ln.strip() for p in pages for ln in p.text.splitlines() if ln.strip()]
            self.docs.append((_norm(pages[0].text)[:200], doc_type, truth, lines))

    def _find(self, content):
        for b in content:
            if isinstance(b, ImageBlock) and hashlib.sha256(b.data).hexdigest() in self.images:
                _, doc_type, truth, _ = self.images[hashlib.sha256(b.data).hexdigest()]
                return doc_type, truth, None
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
                    ev = _plain_evidence(value) if lines is None else _field_evidence(kind, name, value, lines)
                    data[name] = {"value": value, "confidence": 0.95, "evidence": ev}
        return LLMResult(data=data, input_tokens=1000 + len(lines or ()), output_tokens=300, latency_ms=11)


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


def test_only_a_full_live_run_notes_the_models_of_the_recordings(tmp_path):
    entries = _text_docs()
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    for e in entries:
        for name in (e["file"], e["truth"]):
            shutil.copy(DATASET / name, dataset / name)
    (dataset / "manifest.json").write_text(json.dumps(entries))
    docs = [(e["type"], json.loads((DATASET / e["truth"]).read_text()), (DATASET / e["file"]).read_bytes()) for e in entries]
    rec = tmp_path / "rec"

    def live(**kw):
        run.run_eval(mode="live", recordings_dir=rec, dataset_dir=dataset, real_dir=None,
                     client=RecordingClient(OracleClient(docs), rec), log=lambda *_: None, **kw)

    live(ids={entries[0]["id"]})
    assert not (rec / run.MODELS_FILE).exists()  # the other recordings may be from another model
    live()
    settings = get_settings()
    assert json.loads((rec / run.MODELS_FILE).read_text()) == {
        "haiku": settings.haiku_model, "sonnet": settings.sonnet_model}


def test_replay_uses_the_models_the_recordings_were_made_with(recorded, tmp_path, monkeypatch):
    rec = tmp_path / "rec"
    shutil.copytree(recorded["dir"], rec)
    settings = get_settings()
    made_with = {"haiku": settings.haiku_model, "sonnet": settings.sonnet_model}
    (rec / run.MODELS_FILE).write_text(json.dumps(made_with))
    monkeypatch.setattr(settings, "haiku_model", "claude-newer-haiku")
    monkeypatch.setattr(settings, "sonnet_model", "claude-newer-sonnet")
    lines = []
    data = run.run_eval(mode="replay", recordings_dir=rec, out=tmp_path / "r.json", ids=recorded["ids"], log=lines.append)
    assert data["missing_recordings"] == 0
    assert data["models"] == made_with
    assert any("claude-newer-sonnet" in line and "not measured" in line for line in lines)
    assert settings.sonnet_model == "claude-newer-sonnet"  # restored afterwards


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


def test_resume_pays_only_for_calls_without_a_recording(recorded, tmp_path):
    rec = tmp_path / "rec"
    shutil.copytree(recorded["dir"], rec)
    next(rec.glob("*.json")).unlink()  # one of the calls was never recorded
    docs = [(e["type"], json.loads((DATASET / e["truth"]).read_text()), (DATASET / e["file"]).read_bytes()) for e in _text_docs()]

    class Counting(OracleClient):
        calls = 0

        def complete(self, **kw):
            Counting.calls += 1
            return super().complete(**kw)

    data = run.run_eval(
        mode="live", recordings_dir=rec, out=tmp_path / "r.json", ids=recorded["ids"], resume=True,
        client=run._Reuse(rec, RecordingClient(Counting(docs), rec)), log=lambda *_: None,
    )
    assert Counting.calls == 1 and [d["fields"] for d in data["documents"]] == [d["fields"] for d in recorded["live"]["documents"]]
    assert len(list(rec.glob("*.json"))) == len(list(recorded["dir"].glob("*.json")))


def test_resume_counts_only_new_calls_towards_the_cap_and_first_goes_first(recorded, tmp_path):
    rec = tmp_path / "rec"
    shutil.copytree(recorded["dir"], rec)
    last = max(recorded["ids"])
    data = run.run_eval(
        mode="live", recordings_dir=rec, out=tmp_path / "r.json", ids=recorded["ids"], resume=True, max_usd=0.0052,
        first=[last], client=run._Reuse(rec, RecordingClient(OracleClient([]), rec)), log=lambda *_: None,
    )
    assert Decimal(data["cost_usd_total"]) > Decimal("0.0002") and data["aborted"] is False  # reused cost would stop it
    assert data["documents"][0]["id"] == last and len(data["documents"]) == len(recorded["ids"])


class Expensive:
    """Answers with as many tokens as it is allowed to."""

    output_limit = None

    def __init__(self, error=None):
        self.limits, self.error = [], error

    def complete(self, **kw):
        n = min(12_000, self.output_limit)
        self.limits.append(self.output_limit)
        if self.error:
            raise LLMError("timeout", retryable=True, usage_estimate=(1000, n))
        return LLMResult(data={}, input_tokens=1000, output_tokens=n, latency_ms=1, truncated=True)


@pytest.mark.parametrize("error", [False, True])
def test_the_budget_is_never_exceeded_whatever_the_replies_cost(error):
    inner = Expensive(error)
    budget = run._Budget(inner, 0.35)
    call = dict(model="claude-sonnet-5-6", system="s" * 6000, content=[TextBlock("t")], tool=ToolSpec("t", {}), stage="extract")
    for _ in range(10):
        try:
            budget.complete(**call)
        except LLMError:
            pass
    assert 2 <= len(inner.limits) <= 4 and budget.left >= 0 and budget.stopped


def test_a_reply_cut_by_the_budget_is_not_recorded_and_stops_the_run(tmp_path):
    budget = run._Budget(Expensive(), 0.05)
    call = dict(model="claude-sonnet-5-6", system="s", content=[TextBlock("t")], tool=ToolSpec("t", {}), stage="extract")
    with pytest.raises(LLMError):
        RecordingClient(budget, tmp_path).complete(**call)
    assert budget.stopped and not list(tmp_path.iterdir())


def test_a_run_stops_at_the_document_that_the_budget_cannot_pay(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test")
    monkeypatch.setattr(run, "AnthropicClient", lambda key: Expensive())
    data = run.run_eval(mode="live", recordings_dir=tmp_path / "rec", out=tmp_path / "r.json",
                        ids={"inv-001", "agr-001"}, max_usd=0.0001, log=lambda *_: None)
    assert data["aborted"] and data["documents"] == [] and data["not_run"] == ["agr-001", "inv-001"]
    assert not (tmp_path / "rec" / "models.json").exists()


def test_the_run_goes_on_with_documents_that_the_rest_still_pays_for(monkeypatch, tmp_path):
    """A scan needs the expensive model; the text document after it does not."""
    class Cheap(Expensive):
        def complete(self, **kw):
            scan = any(isinstance(b, ImageBlock) for b in kw["content"])
            return LLMResult(data={"type": "invoice" if scan else "other", "confidence": 0.9}, input_tokens=500, output_tokens=50, latency_ms=1)

    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test")
    monkeypatch.setattr(run, "AnthropicClient", lambda key: Cheap())
    data = run.run_eval(mode="live", recordings_dir=tmp_path / "rec", ids={"inv-003", "agr-001"}, first=["inv-003"],
                        max_usd=0.03, log=lambda *_: None)
    assert data["aborted"] and data["not_run"] == ["inv-003"] and [d["id"] for d in data["documents"]] == ["agr-001"]


def test_first_must_name_selected_documents(tmp_path):
    with pytest.raises(ValueError, match="inv-999"):
        run.run_eval(mode="replay", recordings_dir=tmp_path, ids={"inv-001"}, first=["inv-999"], log=lambda *_: None)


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
    assert "| **Accuracy** | 75.0% (3/4) | 100.0% (2/2) |" in md  # separate numbers, never blended
    assert "Worst documents" in md and "inv-002" in md and "total" in md
    assert "vision" in md and "text" in md


def test_report_handles_partial_results_and_errors():
    results = {"mode": "live", "aborted": True, "abort_reason": "max-usd", "not_run": ["x"], "review_threshold": 0.8,
               "documents": [dict(_doc("inv-001", "synthetic", True), status="failed", error="no recording for key abc")]}
    md = report.render(results)
    assert "PARTIAL" in md and "no recording" in md
    assert report.render({"mode": "replay", "documents": []})


def _docs_for(ids):
    manifest = {e["id"]: e for e in json.loads((DATASET / "manifest.json").read_text())}
    es = [manifest[i] for i in ids]
    return [(e["type"], json.loads((DATASET / e["truth"]).read_text()), (DATASET / e["file"]).read_bytes()) for e in es]


class WrongOracle(OracleClient):
    """Corrupts one invoice field and hallucinates a grounded value for a receipt field whose truth is null."""

    def complete(self, *, model, system, content, tool, stage):
        res = super().complete(model=model, system=system, content=content, tool=tool, stage=stage)
        if stage == "classify":
            return res
        doc_type, truth, lines = self._find(content)
        data = copy.deepcopy(res.data)
        if doc_type == "invoice":
            data["vendor"]["value"] = "Wrong Vendor Ltd"
        if doc_type == "receipt":
            assert truth["payment_method"] is None
            merchant = truth["merchant"]
            data["payment_method"] = {
                "value": merchant, "confidence": 0.95, "evidence": next(ln for ln in lines if merchant in ln),
            }
        return LLMResult(data=data, input_tokens=res.input_tokens, output_tokens=res.output_tokens, latency_ms=res.latency_ms)


def test_end_to_end_with_wrong_answers_and_a_missing_recording(tmp_path):
    recorded_ids = ["inv-001", "rcpt-010", "agr-003"]
    rec = tmp_path / "rec"
    run.run_eval(mode="live", recordings_dir=rec, out=tmp_path / "live.json", ids=set(recorded_ids),
                 client=RecordingClient(WrongOracle(_docs_for(recorded_ids)), rec), log=lambda *_: None)
    # agr-001 was never recorded: its recording is missing
    data = run.run_eval(mode="replay", recordings_dir=rec, out=tmp_path / "r.json",
                        ids={*recorded_ids, "agr-001"}, log=lambda *_: None)
    by = {d["id"]: d for d in data["documents"]}
    assert by["agr-001"]["status"] == "failed" and "no recording" in by["agr-001"]["error"]
    assert data["missing_recordings"] == 1
    wrong = {(d["id"], f["name"]) for d in data["documents"] for f in d["fields"] if not f["correct"]}
    assert wrong == {("inv-001", "vendor"), ("rcpt-010", "payment_method")} | {("agr-001", f["name"]) for f in by["agr-001"]["fields"]}
    s = summarize(FieldScore.from_dict(f) for d in data["documents"] for f in d["fields"])
    assert (s["total"], s["correct"]) == (36, 26)
    assert (s["eligible"], s["accepted"], s["accepted_correct"]) == (31, 22, 21)
    assert s["auto_accepted_precision"] == 21 / 22
    assert s["coverage"] == 22 / 31
    assert s["review_adjusted_correct"] == 27  # the corrupted vendor was routed to review
    vendor = next(f for f in by["inv-001"]["fields"] if f["name"] == "vendor")
    assert vendor["review"] and not vendor["accepted"]
    halluc = next(f for f in by["rcpt-010"]["fields"] if f["name"] == "payment_method")
    assert halluc["accepted"] and not halluc["correct"]  # a confident wrong answer is the dangerous case
    md = report.render(data)
    assert "**FAILED DOCUMENTS**: 1 of 4" in md and "1 had no recording" in md
    assert "SUBSET" in md  # selected ids
    assert "| **Auto-accepted precision** | 95.5% (21/22) | n/a |" in md
    assert "| **Coverage** | 71.0% (22/31) | n/a |" in md
    worst = md.split("## Worst documents")[1]
    assert worst.index("agr-001") < worst.index("inv-001") < worst.index("rcpt-010")
    assert "`vendor`: expected `Quillfeather" in worst or "`vendor`: expected" in worst and "Wrong Vendor Ltd" in worst
    # failed documents are excluded from cost figures and counted
    assert "1 excluded" in md


def test_vision_document_through_the_oracle(tmp_path):
    entry = next(e for e in json.loads((DATASET / "manifest.json").read_text()) if e["scanned"] and e["type"] == "invoice")
    docs = _docs_for([entry["id"]])
    rec = tmp_path / "rec"
    run.run_eval(mode="live", recordings_dir=rec, out=tmp_path / "l.json", ids={entry["id"]},
                 client=RecordingClient(OracleClient(docs), rec), log=lambda *_: None)
    data = run.run_eval(mode="replay", recordings_dir=rec, out=tmp_path / "r.json", ids={entry["id"]}, log=lambda *_: None)
    d = data["documents"][0]
    assert d["path"] == "vision" and d["model"] == get_settings().sonnet_model and not d["escalated"]
    assert d["type_pred"] == "invoice"
    assert all(f["correct"] for f in d["fields"]), d["fields"]
    md = report.render(data)
    assert "| Synthetic | vision | 1 (0 excluded)" in md


def test_real_source_flows_through_run_eval(recorded, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "real-001.pdf").write_bytes((DATASET / "inv-001.pdf").read_bytes())
    (real / "real-001.json").write_text((DATASET / "inv-001.json").read_text())
    (real / "manifest.json").write_text(json.dumps([
        {"id": "real-001", "type": "invoice", "file": "real-001.pdf", "truth": "real-001.json"}]))
    data = run.run_eval(mode="replay", recordings_dir=recorded["dir"], out=tmp_path / "r.json", real_dir=real,
                        ids={"inv-001", "real-001"}, log=lambda *_: None)
    assert {d["id"]: d["source"] for d in data["documents"]} == {"inv-001": "synthetic", "real-001": "real"}
    md = report.render(data)
    assert "| **Accuracy** | 100.0% (11/11) | 100.0% (11/11) |" in md


def test_limit_spreads_across_types_and_is_validated(tmp_path):
    entries, _ = run.load_dataset()
    picked = run._select(entries, 6, None, None)
    assert len(picked) == 6 and {e["type"] for e in picked} == {"invoice", "receipt", "agreement"}
    assert [e["id"] for e in picked] == sorted(e["id"] for e in picked)
    with pytest.raises(ValueError):
        run.run_eval(mode="replay", limit=0, out=tmp_path / "x.json", log=lambda *_: None)
    with pytest.raises(SystemExit) as exc:
        run.main(["--mode", "replay", "--limit", "0"])
    assert exc.value.code == 2


def test_narrowed_runs_do_not_overwrite_the_full_result_file(monkeypatch):
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return {"documents": [], "missing_recordings": 0, "cost_usd_total": "0", "aborted": False}

    monkeypatch.setattr(run, "run_eval", fake)
    run.main(["--mode", "replay"])
    assert seen["out"].name == "replay.json"
    run.main(["--mode", "replay", "--limit", "3"])
    assert seen["out"].name == "replay.partial.json"
    run.main(["--mode", "replay", "--types", "invoice"])
    assert seen["out"].name == "replay.partial.json"
    run.main(["--mode", "replay", "--limit", "3", "--out", "/tmp/explicit.json"])
    assert str(seen["out"]) == "/tmp/explicit.json"


def test_interrupted_run_still_writes_an_aborted_file(recorded, tmp_path):
    class Boom:
        def complete(self, **kw):
            raise KeyboardInterrupt

    out = tmp_path / "i.json"
    with pytest.raises(KeyboardInterrupt):
        run.run_eval(mode="live", recordings_dir=tmp_path / "rec", out=out, ids=recorded["ids"], client=Boom(), log=lambda *_: None)
    data = json.loads(out.read_text())
    assert data["aborted"] is True and "KeyboardInterrupt" in data["abort_reason"]
    assert len(data["not_run"]) == 3


def test_report_subset_banner_and_per_source_breakdowns():
    docs = [_doc("inv-001", "synthetic", True), dict(_doc("inv-002", "synthetic", True), status="failed", cost_usd="0"),
            dict(_doc("real-001", "real", True), type_pred="receipt")]
    results = {"mode": "replay", "dataset_size": 40, "selection": {"limit": 3, "types": None, "ids": None},
               "review_threshold": 0.8, "documents": docs}
    md = report.render(results)
    assert md.split("\n")[4].startswith("> **SUBSET**") or "> **SUBSET**: selection={\"limit\": 3}, 3 of 40 documents" in md
    # classification split by source: synthetic 2/2, real 0/1
    assert "| Classification accuracy | 100.0% (2/2) | 0.0% (0/1) |" in md
    assert "| Status: failed | 1 | 0 |" in md and "| Status: saved | 1 | 1 |" in md
    assert "1 excluded" in md
    full = report.render({**results, "dataset_size": 3, "selection": {}})
    assert "SUBSET" not in full


def test_report_flags_documents_without_a_source():
    d = _doc("x-1", "synthetic", True)
    del d["source"]
    md = report.render({"mode": "replay", "documents": [d, _doc("inv-001", "synthetic", True)]})
    assert "UNKNOWN SOURCE" in md and "x-1" in md
    assert "| Documents | 1 | n/a |" in md  # the unknown one is in neither column
