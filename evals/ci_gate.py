"""CI regression gate for the replay eval: python -m evals.ci_gate [--baseline PATH] [--results PATH] [--tolerance 0.01]

Compares a fresh replay run with the committed baseline. Exit codes:
  0  pass (also when there is no baseline yet: prints a ::notice:: and passes)
  1  regression: scalar-field accuracy for synthetic or real documents dropped by more than the
     tolerance (default 0.01 = 1 percentage point), auto-accepted precision dropped by more than 1 point,
     coverage dropped by more than 5 points (both as defined in evals/report.py), or a document that was
     not failed in the baseline now failed; also when the results are not a complete replay run (aborted, narrowed selection, mode other
     than replay) or any baseline document is missing from them
  An aborted, narrowed or non-replay baseline is invalid input (exit 2)
  2  unusable input (missing results file, malformed JSON, unexpected shape)
Synthetic and real documents are gated separately and never blended; a source absent from both files is skipped.
"""

import argparse
import json
import sys
from pathlib import Path

from evals.metrics import summarize
from evals.report import _fields
from evals.run import RESULTS_DIR

SOURCES = ("synthetic", "real")
PRECISION_TOLERANCE = 0.01  # absolute, as a fraction: 1 point
COVERAGE_TOLERANCE = 0.05
FIELD_KEYS = ("name", "kind", "expected", "actual", "correct", "accepted", "confidence", "flags", "review")


class GateInputError(Exception):
    pass


def _check_docs(docs: list, where: str) -> None:
    for i, d in enumerate(docs):
        if not isinstance(d, dict) or not isinstance(d.get("id"), str):
            raise GateInputError(f"{where}: document #{i} is not an object with a string 'id'")
        if "status" in d and not isinstance(d["status"], str):
            raise GateInputError(f"{where}: document {d['id']} has a non-string 'status'")
        fields = d.get("fields", [])
        if isinstance(fields, list) and any(isinstance(f, dict) and not set(FIELD_KEYS) <= set(f) for f in fields):
            raise GateInputError(f"{where}: document {d['id']} has fields missing keys the gate needs ({', '.join(FIELD_KEYS)})")
        if not isinstance(fields, list) or not all(isinstance(f, dict) and isinstance(f.get("correct"), bool) for f in fields):
            raise GateInputError(f"{where}: document {d['id']} has malformed 'fields' (need a list of objects with boolean 'correct')")


def _load(path: Path, label: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise GateInputError(f"cannot read {label} {path}: {exc}") from exc
    except ValueError as exc:
        raise GateInputError(f"{label} {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        raise GateInputError(f"{label} {path} has no 'documents' list")
    if "selection" in data and not isinstance(data["selection"], dict | None):
        raise GateInputError(f"{label} {path} has a malformed 'selection'")
    _check_docs(data["documents"], f"{label} {path}")
    return data


def _run_problems(data: dict) -> list[str]:
    """Reasons a results/baseline file is not a complete full replay run."""
    out = []
    if data.get("mode") != "replay":
        out.append(f"mode is {data.get('mode')!r}, expected 'replay'")
    if data.get("aborted"):
        out.append(f"run was aborted ({data.get('abort_reason') or 'no reason recorded'})")
    narrowed = {k: v for k, v in (data.get("selection") or {}).items() if v}
    if narrowed:
        out.append(f"run used a narrowed selection {narrowed}, not the full dataset")
    return out


def _accuracy(docs: list[dict], source: str) -> tuple[float | None, int, int]:
    fields = [f for d in docs if d.get("source") == source for f in d.get("fields", [])]
    correct = sum(1 for f in fields if f.get("correct"))
    return (correct / len(fields) if fields else None), correct, len(fields)


def _precision_coverage(source: str, b_docs: list[dict], r_docs: list[dict]) -> list[str]:
    """Same definitions as evals/report.py (via summarize): precision = correct accepted / accepted."""
    b = summarize(_fields([d for d in b_docs if d.get("source") == source]))
    r = summarize(_fields([d for d in r_docs if d.get("source") == source]))
    out = []
    for key, label, tol in (("auto_accepted_precision", "auto-accepted precision", PRECISION_TOLERANCE),
                            ("coverage", "coverage", COVERAGE_TOLERANCE)):
        if b[key] is None:
            continue
        if r[key] is None:
            out.append(f"{source}: no {label} in the replay results (baseline {b[key]:.1%})")
        elif b[key] - r[key] > tol + 1e-9:
            out.append(f"{source}: {label} {r[key]:.1%} is {(b[key] - r[key]) * 100:.1f} points below baseline "
                       f"{b[key]:.1%} (tolerance {tol * 100:.1f})")
    return out


def compare(baseline: dict, results: dict, tolerance: float) -> list[str]:
    """Human-readable regression messages; empty means the gate passes."""
    problems: list[str] = [f"results: {p}" for p in _run_problems(results)]
    b_docs, r_docs = baseline["documents"], results["documents"]
    for source in SOURCES:
        b_acc, _, _ = _accuracy(b_docs, source)
        r_acc, rc, rt = _accuracy(r_docs, source)
        if b_acc is None:
            continue
        if r_acc is None:
            problems.append(f"{source}: no scored fields in the replay results (baseline {b_acc:.1%})")
        elif b_acc - r_acc > tolerance + 1e-9:
            problems.append(
                f"{source}: scalar-field accuracy {r_acc:.1%} ({rc}/{rt}) is {(b_acc - r_acc) * 100:.1f} points "
                f"below baseline {b_acc:.1%} (tolerance {tolerance * 100:.1f})"
            )
        problems += _precision_coverage(source, b_docs, r_docs)
    now = {d["id"]: d for d in r_docs}
    for d in b_docs:
        cur = now.get(d["id"])
        if cur is None:
            problems.append(f"document {d['id']} is in the baseline but missing from the replay results")
        elif d.get("status") != "failed" and cur.get("status") == "failed":
            problems.append(f"document {d['id']} was OK in the baseline but failed now: {cur.get('error') or 'no error recorded'}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.ci_gate", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--baseline", type=Path, default=RESULTS_DIR / "baseline.json")
    ap.add_argument("--results", type=Path, default=RESULTS_DIR / "replay.json")
    ap.add_argument("--tolerance", type=float, default=0.01, help="max allowed accuracy drop, as a fraction (default 0.01)")
    args = ap.parse_args(argv)
    if not args.baseline.exists():
        print(f"::notice::eval gate skipped: no baseline at {args.baseline}")
        return 0
    try:
        baseline = _load(args.baseline, "baseline")
        results = _load(args.results, "results")
    except GateInputError as exc:
        print(f"::error::eval gate: {exc}")
        return 2
    invalid = _run_problems(baseline)
    if invalid:
        for p in invalid:
            print(f"::error::eval gate: invalid baseline {args.baseline}: {p}")
        return 2
    problems = compare(baseline, results, args.tolerance)
    for p in problems:
        print(f"::error::eval regression: {p}")
    if problems:
        return 1
    print("eval gate passed: no regression against the baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
