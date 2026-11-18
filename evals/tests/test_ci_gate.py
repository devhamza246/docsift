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
    base, res = [_doc("a", correct=100)], [_doc("a", correct=98, wrong=2)]
    assert _run(tmp_path, base, res, "--tolerance", "0.05") == 0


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
