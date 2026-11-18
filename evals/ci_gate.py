"""CI regression gate for the replay eval: python -m evals.ci_gate [--baseline PATH] [--results PATH] [--tolerance 0.01]

Compares a fresh replay run with the committed baseline. Exit codes:
  0  pass (also when there is no baseline yet: prints a ::notice:: and passes)
  1  regression: scalar-field accuracy for synthetic or real documents dropped by more than the
     tolerance (default 0.01 = 1 percentage point), or a document that was not failed in the baseline
     now failed (or vanished from the results)
  2  unusable input (missing results file, malformed JSON, unexpected shape)
Synthetic and real documents are gated separately and never blended; a source absent from both files is skipped.
"""

import argparse
import json
import sys
from pathlib import Path

from evals.run import RESULTS_DIR

SOURCES = ("synthetic", "real")


class GateInputError(Exception):
    pass


def _load(path: Path, label: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise GateInputError(f"cannot read {label} {path}: {exc}") from exc
    except ValueError as exc:
        raise GateInputError(f"{label} {path} is not valid JSON: {exc}") from exc
    docs = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(docs, list) or not all(isinstance(d, dict) and "id" in d for d in docs):
        raise GateInputError(f"{label} {path} has no 'documents' list of objects with ids")
    return data


def _accuracy(docs: list[dict], source: str) -> tuple[float | None, int, int]:
    fields = [f for d in docs if d.get("source") == source for f in d.get("fields", [])]
    correct = sum(1 for f in fields if f.get("correct"))
    return (correct / len(fields) if fields else None), correct, len(fields)


def compare(baseline: dict, results: dict, tolerance: float) -> list[str]:
    """Human-readable regression messages; empty means the gate passes."""
    problems: list[str] = []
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
    now = {d["id"]: d for d in r_docs}
    for d in b_docs:
        if d.get("status") == "failed":
            continue
        cur = now.get(d["id"])
        if cur is None:
            problems.append(f"document {d['id']} is in the baseline but missing from the replay results")
        elif cur.get("status") == "failed":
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
    problems = compare(baseline, results, args.tolerance)
    for p in problems:
        print(f"::error::eval regression: {p}")
    if problems:
        return 1
    print("eval gate passed: no regression against the baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
