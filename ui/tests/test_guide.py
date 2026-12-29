from pathlib import Path

import httpx
import pytest

import guide
import views
from conftest import PNG
from test_ui import DOC_ID, doc_payload, review_item, texts

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = Path(__file__).resolve().parents[1] / "samples"


# ---- pure state machine ----

def test_steps_shape():
    assert guide.N == 6
    assert [s.event for s in guide.STEPS] == [None, guide.SUBMITTED, guide.RESULT_SHOWN, None, guide.REVIEW_SAVED, None]


def test_clamp_and_back_next_edges():
    st = {}
    guide.restart(st)
    guide.back(st)
    assert st["guide_step"] == 0
    for _ in range(10):
        guide.next(st)
    assert st["guide_step"] == guide.N - 1
    guide.back(st)
    assert st["guide_step"] == guide.N - 2


def test_first_visit_shows_no_inline_guide_and_restart_opens_step_1():
    st = {}
    assert not guide.should_show(st) and st["guide_mode"] == "dismissed"
    assert not hasattr(guide, "start") and not hasattr(guide, "PROMPT_TITLE")
    guide.restart(st)
    assert st["guide_mode"] == "active" and st["guide_step"] == 0


def test_event_advances_only_when_matching_current_step():
    st = {}
    guide.restart(st)  # step 0
    guide.record_event(st, guide.SUBMITTED)  # not the current step's event
    assert st["guide_step"] == 0
    guide.next(st)  # now step 1; stale event must not complete it
    assert st["guide_step"] == 1
    guide.record_event(st, guide.RESULT_SHOWN)  # step 2's event, we are on step 1
    assert st["guide_step"] == 1
    guide.record_event(st, guide.SUBMITTED)
    assert st["guide_step"] == 2


def test_events_never_move_backwards_or_past_end():
    st = {}
    guide.restart(st)
    st["guide_step"] = 5
    guide.record_event(st, guide.SUBMITTED)
    assert st["guide_step"] == 5
    assert guide.auto_advance({guide.SUBMITTED}, 5) == 5
    assert guide.auto_advance({guide.SUBMITTED}, 1) == 2
    assert guide.auto_advance(set(), 1) == 1


def test_restart_clears_events_recorded_before():
    st = {}
    guide.record_event(st, guide.SUBMITTED)
    guide.record_event(st, guide.RESULT_SHOWN)
    guide.restart(st)
    assert st["guide_events"] == set() and st["guide_step"] == 0


def test_events_not_advancing_when_guide_dismissed():
    st = {}
    guide.skip(st)
    guide.record_event(st, guide.SUBMITTED)
    assert st["guide_step"] == 0 and not guide.should_show(st)


def test_skip_and_finish_persist_and_restart_resets():
    st = {}
    guide.skip(st)
    assert not guide.should_show(st)
    guide.init(st)  # idempotent across reruns
    assert not guide.should_show(st)
    guide.restart(st)
    assert guide.should_show(st) and st["guide_step"] == 0
    guide.finish(st)
    assert st["guide_done"] and not guide.should_show(st)


def test_result_text_uses_only_constants_and_numbers():
    st = {}
    guide.record_result(st, "<script>", 3, "<b>1</b>", "x")
    r = st["guide_result"]
    assert r == {"status": "", "review_count": 3, "cost": "", "latency_ms": None}
    guide.record_result(st, "needs_review", 2, "0.012000", 2300)
    text, _ = guide.step_text(3, st["guide_result"])
    assert "Needs review" in text and "2 fields" in text and "$0.012000" in text and "2300 ms" in text
    assert "0.8 and above" in text and "0.5 to 0.8" in text and "below 0.5" in text


def test_step5_variants():
    review, _ = guide.step_text(4, {"status": "needs_review", "review_count": 2})
    assert "2 fields" in review and "Review queue" in review and "Save" in review
    none, _ = guide.step_text(4, {"status": "saved", "review_count": 0})
    assert "scanned receipt" in none


def test_welcome_and_numbers_text():
    w, _ = guide.step_text(0, None)
    assert "not shown to other visitors" in w and "third-party model API" in w and "up to 6 hours" in w
    n, _ = guide.step_text(5, None)
    assert guide.MEASURED_ACCURACY in n and "40 synthetic documents" in n


def test_readme_matches_measured_accuracy():
    readme = (ROOT / "README.md").read_text()
    results = readme.split("## Results", 1)[1].split("\n## ", 1)[0]
    assert f"{guide.MEASURED_ACCURACY} (320/321)" in results
    assert f"{guide.MEASURED_ACCURACY} scalar-field accuracy after one tuning round" in readme
    assert guide.step_text(5, None)[0].count(f"{guide.MEASURED_ACCURACY} scalar-field accuracy after one tuning round") == 1


# ---- samples ----

def test_sample_files_exist_valid_and_small():
    total = 0
    for name, *_ in views.SAMPLES.values():
        data = (SAMPLES / name).read_bytes()
        assert data[:4] == b"%PDF"
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            assert len(pdf) >= 1
        total += len(data)
    assert total < 100_000
    assert len(list(SAMPLES.iterdir())) == 3


# ---- through the real app ----

def btn(at, key):
    return at.button(key=key)


def step_line(at):
    return next((c.value for c in at.caption if c.value.startswith("Guided walkthrough: step")), "")


def fresh(app_test):
    return app_test().run()


def poll_fast(monkeypatch, stub):
    monkeypatch.setattr(views, "POLL_EVERY", 0.01)
    monkeypatch.setattr(views, "POLL_MAX", 0.5)
    stub.set("POST", "/documents", status=202, json={"id": DOC_ID})


def open_at_step_2(at):
    btn(at, "guide_open").click().run()
    btn(at, "guide_next").click().run()


def test_first_visit_has_no_inline_prompt_card_but_keeps_the_privacy_notice(app_test):
    at = fresh(app_test)
    assert not at.exception
    assert step_line(at) == "" and not any("New here?" in m.value for m in at.markdown)
    assert not [b for b in at.button if b.key in ("guide_start", "guide_nothanks")]
    assert btn(at, "guide_open") and btn(at, "tour_btn")
    t = texts(at)
    assert "not shown to other visitors" in t and "up to 6 hours" in t and "third-party model API" in t
    assert "sensitive or real personal documents" in t


def test_guide_button_opens_it_and_next_leads_to_step_2(app_test):
    at = fresh(app_test)
    open_at_step_2(at)
    assert "step 2 of 6" in step_line(at)
    assert "Use this sample" in texts(at)


def test_sample_submit_to_saved_result_advances_to_step_4(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved", extractions=[{"type": "invoice", "pages": [1], "fields": {}, "issues": []}]))
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    assert not at.exception
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert b"sample-invoice.pdf" in post.content and b"%PDF" in post.content
    assert "step 4 of 6" in step_line(at)
    assert "Saved: every required field was confident" in texts(at)
    assert "0 fields sent to review" in texts(at)


def test_sample_upload_forwards_visitor_ip(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.headers = {"X-Forwarded-For": "203.0.113.9"}
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved"))
    at = fresh(app_test)
    btn(at, "use_sample").click().run()
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert post.headers["x-forwarded-for"] == "203.0.113.9"


def test_needs_review_gives_step5_instruction_and_save_completes(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="needs_review"))
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", "/review/22222222-2222-2222-2222-222222222222", json={"ok": True})
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    assert "step 4 of 6" in step_line(at) and "1 field sent to review" in texts(at)
    btn(at, "guide_next").click().run()
    assert "step 5 of 6" in step_line(at)
    assert "1 field needs a person" in texts(at)
    btn(at, "save_22222222-2222-2222-2222-222222222222").click().run()
    assert "step 6 of 6" in step_line(at)


def test_duplicate_response_says_already_processed(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.set("POST", "/documents", status=200, json={"id": DOC_ID, "duplicate": True})
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved"))
    at = fresh(app_test)
    btn(at, "use_sample").click().run()
    assert any("already processed, showing the result" in i.value for i in at.info)


def test_missing_sample_shows_error_not_exception(app_test, monkeypatch):
    monkeypatch.setattr(views, "SAMPLES_DIR", Path("/nonexistent-samples"))
    at = fresh(app_test)
    btn(at, "use_sample").click().run()
    assert not at.exception
    assert any("not available" in e.value for e in at.error)


def test_skip_hides_guide_and_rerun_keeps_it_hidden(app_test):
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "guide_skip").click().run()
    assert step_line(at) == ""
    at.run()
    assert step_line(at) == ""


def test_header_button_reopens_at_step_1(app_test):
    at = fresh(app_test)
    btn(at, "guide_open").click().run()
    btn(at, "guide_skip").click().run()
    assert step_line(at) == ""
    btn(at, "guide_open").click().run()
    assert "step 1 of 6" in step_line(at)


def test_receipt_button_preselects_sample(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved", extractions=[{"type": "invoice", "pages": [1], "fields": {}, "issues": []}]))
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    btn(at, "guide_next").click().run()
    btn(at, "guide_receipt").click().run()
    assert at.session_state["sample_pick"] == "receipt"


def test_step5_branches_by_status():
    failed, _ = guide.step_text(4, {"status": "failed", "review_count": 0})
    unsup, _ = guide.step_text(4, {"status": "unsupported", "review_count": 0})
    for t in (failed, unsup):
        assert "not processed" in t and "nothing to review" in t and "That is the goal" not in t
    saved, _ = guide.step_text(4, {"status": "saved", "review_count": 0})
    assert "That is the goal" in saved
    weird, _ = guide.step_text(4, {"status": "", "review_count": 0})
    assert "That is the goal" not in weird and "does not recognise" in weird
    assert "No result yet" in guide.step_text(4, None)[0]


def test_tick_only_for_steps_already_passed():
    st = {}
    guide.restart(st)
    guide.record_event(st, guide.SUBMITTED)  # step 1 not reached yet
    guide.next(st)
    assert not guide.tick_shown(st, 1)
    guide.next(st)
    guide.back(st)  # step 1 again, but now passed through
    assert guide.tick_shown(st, 1)
    guide.restart(st)
    assert not guide.tick_shown(st, 1)


# ---- failure paths through the app ----

@pytest.mark.parametrize("code", [413, 415, 422, 429, 503])
def test_upload_errors_keep_guide_on_step_2(app_test, stub, code):
    stub.set("POST", "/documents", status=code, json={"detail": "nope"})
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    assert not at.exception
    assert "step 2 of 6" in step_line(at)
    assert guide.SUBMITTED not in at.session_state["guide_events"]
    assert len(at.error) + len(at.warning) >= 1


@pytest.mark.parametrize("status,phrase", [
    ("failed", "could not be processed"), ("unsupported", "no page is an invoice, receipt or service agreement"),
])
def test_failed_and_unsupported_results_advance_to_step_4(app_test, stub, monkeypatch, status, phrase):
    poll_fast(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status=status, extractions=[], status_reason="why"))
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    assert not at.exception and "step 4 of 6" in step_line(at)
    assert phrase in texts(at)
    btn(at, "guide_next").click().run()
    t = texts(at)
    assert "not processed into fields" in t and "That is the goal" not in t
    assert btn(at, "guide_receipt") and btn(at, "guide_back") and btn(at, "guide_next")


def test_unknown_status_never_echoed_in_guide(app_test, stub, monkeypatch):
    # an unknown status is not terminal for the poller, so it times out; the guide must not echo it and keeps Next
    poll_fast(monkeypatch, stub)
    monkeypatch.setattr(views, "POLL_MAX", 0.05)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="weird<b>x</b>"))
    at = fresh(app_test)
    open_at_step_2(at)
    btn(at, "use_sample").click().run()
    assert not at.exception
    assert "step 3 of 6" in step_line(at) and btn(at, "guide_next")
    assert not any("weird" in c.value for c in at.caption)
    assert not any("weird" in m.value for m in at.markdown)


def test_unrecognised_status_in_result_state_shows_safe_fallback(app_test):
    at = app_test()
    at.session_state["guide_mode"] = "active"
    at.session_state["guide_step"] = 3
    guide.record_result(at.session_state, "weird<b>x</b>", 2, "0.1", 5)
    at.run()
    assert "does not recognise" in texts(at) and "weird" not in texts(at) and btn(at, "guide_next")


def test_new_submission_clears_previous_result(app_test, stub, monkeypatch):
    poll_fast(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved", extractions=[{"type": "invoice", "pages": [1], "fields": {}, "issues": []}]))
    at = fresh(app_test)
    btn(at, "use_sample").click().run()
    assert at.session_state["guide_result"]["status"] == "saved"
    stub.set("POST", "/documents", status=503, json={"detail": "x"})
    btn(at, "use_sample").click().run()
    assert "guide_result" not in at.session_state
