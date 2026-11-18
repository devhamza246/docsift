import json

from evals import ci_gate


def _field(correct: bool) -> dict:
    return {"name": "f", "kind": "text", "expected": "a", "actual": "a" if correct else "b",
            "correct": correct, "accepted": True, "confidence": 0.9, "flags": [], "review": False}


def _doc(doc_id: str, source: str = "synthetic", correct: int = 10, wrong: int = 0, status: str = "done") -> dict:
    return {"id": doc_id, "source": source, "status": status,
            "fields": [_field(True)] * correct + [_field(False)] * wrong}


def _write(path, docs, **extra):
    data = {"mode": "replay", "aborted": False, "selection": {"limit": None, "types": None, "ids": None}, "documents": docs}
    data.update(extra)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _run(tmp_path, baseline_docs, results_docs, *extra, results_meta=None, baseline_meta=None):
    b = _write(tmp_path / "baseline.json", baseline_docs, **(baseline_meta or {}))
    r = _write(tmp_path / "replay.json", results_docs, **(results_meta or {}))
    return ci_gate.main(["--baseline", str(b), "--results", str(r), *extra])


def test_identical_passes(tmp_path):
    docs = [_doc("a"), _doc("b", source="real", correct=9, wrong=1)]
    assert _run(tmp_path, docs, docs) == 0


def test_drop_within_tolerance_passes(tmp_path, capsys):
    # 200 fields: 100% -> 99.5% (0.5 point drop)
    assert _run(tmp_path, [_doc("a", correct=200)], [_doc("a", correct=199, wrong=1)]) == 0


def test_drop_over_tolerance_fails(tmp_path, capsys):
    # 100% -> 98% (2 point drop)
    code = _run(tmp_path, [_doc("a", correct=100)], [_doc("a", correct=98, wrong=2)])
    assert code == 1
    assert "synthetic" in capsys.readouterr().out


def test_improvement_passes(tmp_path):
    assert _run(tmp_path, [_doc("a", correct=90, wrong=10)], [_doc("a", correct=100)]) == 0


def test_sources_are_separate(tmp_path, capsys):
    base = [_doc("s", correct=100), _doc("r", source="real", correct=100)]
    # synthetic improves by a lot is irrelevant; the real drop must still fail
    res = [_doc("s", correct=100), _doc("r", source="real", correct=90, wrong=10)]
    assert _run(tmp_path, base, res) == 1
    assert "real" in capsys.readouterr().out


def test_real_absent_in_both_is_fine(tmp_path):
    docs = [_doc("s")]
    assert _run(tmp_path, docs, docs) == 0


def test_real_missing_from_results_fails(tmp_path):
    base = [_doc("s"), _doc("r", source="real")]
    assert _run(tmp_path, base, [_doc("s")]) == 1


def test_newly_failed_document_fails_even_if_accuracy_holds(tmp_path, capsys):
    base = [_doc("a", correct=1000), _doc("b", correct=0, wrong=0)]
    res = [_doc("a", correct=1000), _doc("b", correct=0, wrong=0, status="failed")]
    assert _run(tmp_path, base, res) == 1
    assert "b" in capsys.readouterr().out


def test_already_failed_document_is_not_new(tmp_path):
    docs = [_doc("a", correct=10), _doc("b", correct=0, status="failed")]
    assert _run(tmp_path, docs, docs) == 0


def test_custom_tolerance(tmp_path):
    # the two wrong fields went to review (not accepted): accuracy drops 2 points, precision stays 100%
    wrong_in_review = {"id": "a", "source": "synthetic", "status": "done",
                       "fields": [_field(True)] * 98 + [{**_field(False), "accepted": False, "review": True}] * 2}
    assert _run(tmp_path, [_doc("a", correct=100)], [wrong_in_review], "--tolerance", "0.05") == 0


def test_missing_baseline_passes_with_notice(tmp_path, capsys):
    r = _write(tmp_path / "replay.json", [_doc("a")])
    code = ci_gate.main(["--baseline", str(tmp_path / "nope.json"), "--results", str(r)])
    assert code == 0
    assert "::notice::" in capsys.readouterr().out


def test_malformed_json_is_exit_2(tmp_path):
    b = tmp_path / "baseline.json"
    b.write_text("{not json", encoding="utf-8")
    r = _write(tmp_path / "replay.json", [_doc("a")])
    assert ci_gate.main(["--baseline", str(b), "--results", str(r)]) == 2
    assert ci_gate.main(["--baseline", str(r), "--results", str(b)]) == 2


def test_missing_results_is_exit_2(tmp_path):
    b = _write(tmp_path / "baseline.json", [_doc("a")])
    assert ci_gate.main(["--baseline", str(b), "--results", str(tmp_path / "nope.json")]) == 2


def test_wrong_shape_is_exit_2(tmp_path):
    b = tmp_path / "baseline.json"
    b.write_text("[1, 2]", encoding="utf-8")
    r = _write(tmp_path / "replay.json", [_doc("a")])
    assert ci_gate.main(["--baseline", str(b), "--results", str(r)]) == 2


def test_boundary_exactly_one_point_passes_and_a_bit_more_fails(tmp_path):
    base = [_doc("a", correct=1000)]
    assert _run(tmp_path, base, [_doc("a", correct=990, wrong=10)]) == 0
    assert _run(tmp_path, base, [_doc("a", correct=989, wrong=11)]) == 1


def test_aborted_results_fail(tmp_path, capsys):
    docs = [_doc("a")]
    assert _run(tmp_path, docs, docs, results_meta={"aborted": True}) == 1
    assert "aborted" in capsys.readouterr().out


def test_narrowed_selection_fails(tmp_path, capsys):
    docs = [_doc("a")]
    for sel in ({"limit": 5}, {"types": ["invoice"]}, {"ids": ["a"]}):
        meta = {"selection": {"limit": None, "types": None, "ids": None, **sel}}
        assert _run(tmp_path, docs, docs, results_meta=meta) == 1
    assert "selection" in capsys.readouterr().out


def test_wrong_mode_fails(tmp_path, capsys):
    docs = [_doc("a")]
    assert _run(tmp_path, docs, docs, results_meta={"mode": "live"}) == 1
    assert "mode" in capsys.readouterr().out


def test_fewer_documents_than_baseline_fails_even_if_dropped_ones_were_failed(tmp_path, capsys):
    base = [_doc("a"), _doc("b", correct=0, status="failed")]
    assert _run(tmp_path, base, [_doc("a")]) == 1
    assert "b" in capsys.readouterr().out


def test_aborted_or_subset_baseline_is_invalid(tmp_path):
    docs = [_doc("a")]
    assert _run(tmp_path, docs, docs, baseline_meta={"aborted": True}) == 2
    assert _run(tmp_path, docs, docs, baseline_meta={"selection": {"limit": 3, "types": None, "ids": None}}) == 2
    assert _run(tmp_path, docs, docs, baseline_meta={"mode": "live"}) == 2


def test_malformed_documents_are_exit_2_not_traceback(tmp_path):
    good = [_doc("a")]
    for bad in ([{"id": "a", "source": "synthetic", "status": "done", "fields": "nope"}],
                [{"id": "a", "source": "synthetic", "status": "done", "fields": [1]}],
                [{"id": "a", "source": "synthetic", "status": "done", "fields": [{"name": "f"}]}],
                ["x"], [{"source": "real"}]):
        assert _run(tmp_path, good, bad) == 2
        assert _run(tmp_path, bad, good) == 2


# ---- auto-accepted precision and coverage (M14) -----------------------------------


def _acc_field(correct: bool, accepted: bool = True) -> dict:
    f = _field(correct)
    f["accepted"], f["review"] = accepted, not accepted
    return f


def _pc_doc(doc_id, *, right_accepted, wrong_accepted=0, not_accepted=0, source="synthetic"):
    fields = ([_acc_field(True)] * right_accepted + [_acc_field(False)] * wrong_accepted
              + [_acc_field(True, accepted=False)] * not_accepted)
    return {"id": doc_id, "source": source, "status": "done", "fields": fields}


def test_precision_drop_over_one_point_fails_even_when_accuracy_is_flat(tmp_path, capsys):
    # accuracy stays 100% -> 99% (within tolerance) but precision 100% -> 97.8%: wrong values were accepted
    base = [_pc_doc("a", right_accepted=100)]
    now = [_pc_doc("a", right_accepted=89, wrong_accepted=1, not_accepted=0)]
    assert _run(tmp_path, base, now, "--tolerance", "0.5") == 1
    assert "auto-accepted precision" in capsys.readouterr().out


def test_precision_drop_within_one_point_passes(tmp_path):
    base = [_pc_doc("a", right_accepted=200)]
    now = [_pc_doc("a", right_accepted=199, wrong_accepted=1)]
    assert _run(tmp_path, base, now, "--tolerance", "0.5") == 0


def test_coverage_drop_over_five_points_fails(tmp_path, capsys):
    base = [_pc_doc("a", right_accepted=100)]
    now = [_pc_doc("a", right_accepted=90, not_accepted=10)]  # coverage 100% -> 90%, accuracy and precision flat
    assert _run(tmp_path, base, now) == 1
    out = capsys.readouterr().out
    assert "coverage" in out and "auto-accepted precision" not in out


def test_coverage_drop_within_five_points_passes(tmp_path):
    base = [_pc_doc("a", right_accepted=100)]
    now = [_pc_doc("a", right_accepted=96, not_accepted=4)]
    assert _run(tmp_path, base, now) == 0


def test_precision_and_coverage_use_report_definitions():
    from evals.metrics import summarize
    from evals.report import _fields

    docs = [_pc_doc("a", right_accepted=3, wrong_accepted=1, not_accepted=2)]
    s = summarize(_fields(docs))
    assert s["auto_accepted_precision"] == 0.75 and s["coverage"] == 4 / 6
    assert ci_gate._precision_coverage("synthetic", docs, docs) == []


def test_fields_missing_gate_keys_are_unusable_input(tmp_path, capsys):
    bad = {"id": "a", "source": "synthetic", "status": "done", "fields": [{"correct": True}]}
    assert _run(tmp_path, [bad], [bad]) == 2
