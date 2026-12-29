"""Validate evals/dataset/real/ before spending money on a live run.

    python -m evals.check_real [--dir PATH]

Checks the manifest, the files, the truth keys and value formats, and prints a per-type count. Exit 0 = ready,
1 = problems found. It never calls a model and never prints document contents.
"""
import argparse
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.schemas.registry import FIELD_KINDS, OTHER_DETAILS

REAL_DIR = Path(__file__).resolve().parent / "dataset" / "real"
MIN_PER_TYPE = 5  # below this a per-type figure is anecdote; warn, do not fail
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LINE_COLS = {"description", "quantity", "unit_price", "amount"}


def _check_value(kind: str, v) -> str | None:
    if v is None:
        return None
    if kind in ("amount", "amount_sum"):
        try:
            Decimal(str(v))
        except InvalidOperation:
            return f"not a decimal: {v!r}"
    elif kind == "date" and not (isinstance(v, str) and _ISO.match(v)):
        return f"not an ISO date (YYYY-MM-DD): {v!r}"
    elif kind == "list_str" and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
        return "must be a list of strings"
    elif kind == "str" and not isinstance(v, str):
        return f"must be a string: {v!r}"
    elif kind == "line_items":
        if not isinstance(v, list):
            return "must be a list of rows"
        for i, row in enumerate(v):
            if not isinstance(row, dict) or set(row) - _LINE_COLS:
                return f"row {i}: columns must be within {sorted(_LINE_COLS)}"
    return None


def check(directory: Path) -> tuple[list[str], list[str], dict[str, int]]:
    errors: list[str] = []
    warnings: list[str] = []
    counts: dict[str, int] = {}
    manifest = directory / "manifest.json"
    if not manifest.exists():
        return [f"{manifest} does not exist"], warnings, counts
    try:
        entries = json.loads(manifest.read_text())
    except json.JSONDecodeError as e:
        return [f"manifest.json is not valid JSON: {e}"], warnings, counts
    seen: set[str] = set()
    for e in entries:
        i = e.get("id", "?")
        if i in seen:
            errors.append(f"{i}: duplicate id")
        seen.add(i)
        t = e.get("type")
        if t not in FIELD_KINDS:
            errors.append(f"{i}: type must be one of {sorted(FIELD_KINDS)}, got {t!r}")
            continue
        counts[t] = counts.get(t, 0) + 1
        if not (directory / e.get("file", "")).is_file():
            errors.append(f"{i}: PDF {e.get('file')!r} not found")
        tp = directory / e.get("truth", "")
        if not tp.is_file():
            errors.append(f"{i}: truth file {e.get('truth')!r} not found")
            continue
        try:
            truth = json.loads(tp.read_text())
        except json.JSONDecodeError as ex:
            errors.append(f"{i}: truth is not valid JSON: {ex}")
            continue
        kinds = FIELD_KINDS[t]
        for k in set(truth) - set(kinds) - {OTHER_DETAILS}:
            errors.append(f"{i}: unknown truth field {k!r} for type {t}")
        for k, v in truth.items():
            if k in kinds and (msg := _check_value(kinds[k], v)):
                errors.append(f"{i}.{k}: {msg}")
        if not any(truth.get(k) is not None for k in kinds):
            errors.append(f"{i}: truth is empty")
    for t, n in counts.items():
        if n < MIN_PER_TYPE:
            warnings.append(f"only {n} {t} documents; per-type results will be anecdotal (aim for {MIN_PER_TYPE}+)")
    if not entries:
        errors.append("manifest has no documents")
    return errors, warnings, counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.check_real", description=__doc__)
    ap.add_argument("--dir", type=Path, default=REAL_DIR)
    args = ap.parse_args(argv)
    errors, warnings, counts = check(args.dir)
    print(f"documents by type: {counts or 'none'}")
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    if not errors:
        print("OK. Next: make eval-real  (live run, real documents only; spends real money)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
