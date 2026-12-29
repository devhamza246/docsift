"""Markdown report from eval result files: python -m evals.report [results.json ...] [--md PATH]

Each results file is reported on its own (live and replay are never merged), and within a file
synthetic and real documents are always separate columns, never blended into one number.
"""

import argparse
import json
import math
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from evals.metrics import FieldScore, summarize
from evals.run import RESULTS_DIR

SOURCES = ("synthetic", "real")
WORST_N = 10
VALUE_MAX = 60


def pct(num: int | float | None, detail: str = "") -> str:
    if num is None:
        return "n/a"
    return f"{num * 100:.1f}%" + (f" ({detail})" if detail else "")


def percentile(values: list, p: float):
    """Nearest-rank percentile; None for no data."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def _cell(v) -> str:
    s = "null" if v is None else (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    s = s.replace("|", "/").replace("`", "'").replace("\n", " ")
    return s if len(s) <= VALUE_MAX else s[: VALUE_MAX - 1] + "…"


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def _fields(docs: list[dict]) -> list[FieldScore]:
    return [FieldScore.from_dict(f) for d in docs for f in d.get("fields", [])]


def _acc(fields: list[FieldScore]) -> str:
    s = summarize(fields)
    return pct(s["accuracy"], f"{s['correct']}/{s['total']}")


def _by_source(docs: list[dict]) -> dict[str, list[dict]]:
    return {s: [d for d in docs if d.get("source") == s] for s in SOURCES}


def _money(d: Decimal | None) -> str:
    return "n/a" if d is None else f"${d:.4f}"


def render(results: dict, title: str = "Docsift eval report") -> str:
    docs: list[dict] = results.get("documents", [])
    src = _by_source(docs)
    out: list[str] = [f"# {title}", ""]
    meta = [f"mode: **{results.get('mode', '?')}**", f"documents: {len(docs)}"]
    if results.get("models"):
        meta.append("models: " + ", ".join(f"{k} `{v}`" for k, v in results["models"].items()))
    if "review_threshold" in results:
        meta.append(f"review threshold: {results['review_threshold']}")
    if results.get("timestamp"):
        meta.append(f"run at: {results['timestamp']}")
    if results.get("dataset_manifest_sha256"):
        meta.append(f"manifest sha256: `{results['dataset_manifest_sha256'][:12]}`")
    out += ["; ".join(meta), ""]
    sel = {k: v for k, v in (results.get("selection") or {}).items() if v}
    size = results.get("dataset_size")
    if sel or (size is not None and len(docs) < size):
        out += [f"> **SUBSET**: selection={json.dumps(sel, sort_keys=True) if sel else 'none'}, "
                f"{len(docs)} of {size if size is not None else '?'} documents. This is NOT the full dataset result.", ""]
    bad = [d for d in docs if d["status"] in ("failed", "unsupported")]
    if bad:
        miss = sum("no recording" in (d.get("error") or "") for d in docs)
        out += [f"> **FAILED DOCUMENTS**: {len(bad)} of {len(docs)} documents failed or were unsupported"
                f"{f' ({miss} had no recording)' if miss else ''}; figures below include them as wrong.", ""]
    unknown = [d["id"] for d in docs if d.get("source") not in SOURCES]
    if unknown:
        out += [f"> **UNKNOWN SOURCE**: {len(unknown)} documents have no valid `source` and are excluded from every "
                f"Synthetic/Real column: {', '.join(unknown[:10])}", ""]
    if results.get("aborted") or results.get("not_run"):
        out += [f"> **PARTIAL RUN**: {results.get('abort_reason') or 'incomplete'}; "
                f"{len(results.get('not_run', []))} documents not run. Numbers below cover only the documents run.", ""]

    out += ["## Headline: scalar-field accuracy", "",
            "Synthetic and real results are reported separately and are not blended into one number. "
            "Every schema field except line items counts; failed and unsupported documents score every field wrong.", ""]
    rows = [["Documents", *(str(len(src[s])) if src[s] else "n/a" for s in SOURCES)],
            ["Scalar fields", *(str(len(_fields(src[s]))) if src[s] else "n/a" for s in SOURCES)],
            ["**Accuracy**", *(_acc(_fields(src[s])) if src[s] else "n/a" for s in SOURCES)]]
    f1 = {s: [d["line_item_f1"] for d in src[s] if d.get("line_item_f1") is not None] for s in SOURCES}
    rows.append(["Line-item F1 (mean over documents with line-item truth)", *(pct(sum(f1[s]) / len(f1[s])) if f1[s] else "n/a" for s in SOURCES)])
    out += [_table(["", "Synthetic", "Real"], rows), ""]

    extra = {s: [d["other_details"] for d in src[s] if d.get("other_details")] for s in SOURCES}
    if any(extra.values()):
        def total(s, key):
            return sum(e[key] for e in extra[s])

        out += ["## Other details", "", "The open list for everything that has no field of its own. Not part of the accuracy above.", "",
                _table(["", "Synthetic", "Real"], [
                    ["Entries kept", *(str(total(s, "count")) if extra[s] else "n/a" for s in SOURCES)],
                    ["Entries with a number that is not in the text", *(str(total(s, "not_in_text")) if extra[s] else "n/a" for s in SOURCES)],
                    ["Entries that repeat a field", *(str(total(s, "repeated")) if extra[s] else "n/a" for s in SOURCES)],
                    ["Documents that say something is missing", *(str(total(s, "said_incomplete")) if extra[s] else "n/a" for s in SOURCES)],
                    ["Labelled details found", *(
                        f"{total(s, 'expected_found')}/{total(s, 'expected')}" if extra[s] and total(s, "expected") else "n/a" for s in SOURCES)],
                ]), ""]

    out += ["## Accuracy by document type", ""]
    types = sorted({d["type_expected"] for d in docs})
    rows = []
    for t in types:
        rows.append([t, *(
            (f"{_acc(_fields([d for d in src[s] if d['type_expected'] == t]))}, {sum(d['type_expected'] == t for d in src[s])} docs"
             if any(d["type_expected"] == t for d in src[s]) else "n/a") for s in SOURCES)])
    out += [_table(["Type", "Synthetic", "Real"], rows) if rows else "_no documents_", ""]

    out += ["## Accuracy by field", ""]
    rows = []
    keys = sorted({(d["type_expected"], f["name"]) for d in docs for f in d.get("fields", [])})
    for t, name in keys:
        cells = []
        for s in SOURCES:
            fs = [f for f in _fields([d for d in src[s] if d["type_expected"] == t]) if f.name == name]
            cells.append(_acc(fs) if fs else "n/a")
        rows.append([f"{t}.{name}", *cells])
    out += [_table(["Field", "Synthetic", "Real"], rows) if rows else "_no documents_", ""]

    out += ["## Auto-accepted precision and coverage", "",
            "Accepted = saved by the product without review (review flag off, value non-null). "
            "Precision = correct accepted / accepted. Coverage = accepted / fields where truth or prediction is non-null "
            "(null/null fields are correct for accuracy but excluded here).", ""]
    sums = {s: summarize(_fields(src[s])) for s in SOURCES}
    rows = [
        ["**Auto-accepted precision**", *(pct(sums[s]["auto_accepted_precision"], f"{sums[s]['accepted_correct']}/{sums[s]['accepted']}") if src[s] else "n/a" for s in SOURCES)],
        ["**Coverage**", *(pct(sums[s]["coverage"], f"{sums[s]['accepted']}/{sums[s]['eligible']}") if src[s] else "n/a" for s in SOURCES)],
    ]
    out += [_table(["", "Synthetic", "Real"], rows), ""]

    out += ["## Review-adjusted accuracy (NOT raw accuracy)", "",
            "Counts every field sent to human review as correct, because a reviewer fixes it. This is the accuracy of the "
            "product plus a diligent human, not of the model output; it is never lower than the headline number.", ""]
    rows = [["Review-adjusted accuracy", *(pct(sums[s]["review_adjusted_accuracy"], f"{sums[s]['review_adjusted_correct']}/{sums[s]['total']}") if src[s] else "n/a" for s in SOURCES)]]
    out += [_table(["", "Synthetic", "Real"], rows), ""]

    out += ["## Classification, escalation and status", ""]

    def per_source(fn) -> list[str]:
        return [fn(src[s]) if src[s] else "n/a" for s in SOURCES]

    def classif(ds):
        ok = sum(d["type_pred"] == d["type_expected"] for d in ds)
        return pct(ok / len(ds), f"{ok}/{len(ds)}")

    def esc_rate(ds, text_only=False):
        sel = [d for d in ds if d["status"] not in ("failed", "unsupported") and (not text_only or d["path"] == "text")]
        n = sum(d["escalated"] for d in sel)
        return pct(n / len(sel), f"{n}/{len(sel)}") if sel else "n/a"

    rows = [["Classification accuracy", *per_source(classif)],
            ["Escalation rate (documents with an extraction)", *per_source(esc_rate)],
            ["Escalation rate (text path only; scans go straight to Sonnet)", *per_source(lambda ds: esc_rate(ds, True))]]
    statuses = sorted({d["status"] for d in docs if d.get("source") in SOURCES})
    for st in statuses:
        rows.append([f"Status: {st}", *per_source(lambda ds, st=st: str(sum(d["status"] == st for d in ds)))])
    out += [_table(["Metric", "Synthetic", "Real"], rows), ""]

    out += ["## Cost and latency by path", "",
            "Cost is computed from recorded token counts at the pricing table in the repo (replay mode spends nothing). "
            "Percentiles are nearest-rank. Latency is the sum of LLM call latencies per document. Failed and unsupported "
            "documents are excluded from these figures (their count is shown) so they cannot pull cost down.", ""]
    rows = []
    for s_name in SOURCES:
        for path in ("text", "vision", "all"):
            allsel = [d for d in src[s_name] if path == "all" or d["path"] == path]
            sel = [d for d in allsel if d["status"] not in ("failed", "unsupported")]
            excl = len(allsel) - len(sel)
            if not sel:
                rows.append([s_name.capitalize(), path, f"0 ({excl} excluded)" if allsel else "0", "n/a", "n/a", "n/a", "n/a", "n/a"])
                continue
            cost = [Decimal(d["cost_usd"]) for d in sel]
            lat = [d["latency_ms"] for d in sel]
            rows.append([s_name.capitalize(), path, f"{len(sel)} ({excl} excluded)", _money(sum(cost) / len(cost)),
                         _money(percentile(cost, 50)), _money(percentile(cost, 95)),
                         f"{percentile(lat, 50)} ms", f"{percentile(lat, 95)} ms"])
    out += [_table(["Source", "Path", "Docs (failed/unsupported excluded)", "Cost mean", "Cost p50", "Cost p95", "Latency p50", "Latency p95"], rows), ""]

    failed = [d for d in docs if d.get("error")]
    if failed:
        out += ["## Failed documents with a reason", ""]
        out += [f"- `{d['id']}`: {_cell(d['error'])}" for d in failed]
        out += [""]

    out += [f"## Worst documents (top {WORST_N} by incorrect fields)", ""]
    ranked = []
    for d in docs:
        wrong = [f for f in d.get("fields", []) if not f["correct"]]
        if wrong:
            ranked.append((-len(wrong), d.get("line_item_f1") if d.get("line_item_f1") is not None else 1.0, d["id"], d, wrong))
    ranked.sort(key=lambda r: r[:3])
    if not ranked:
        out += ["_no incorrect fields_", ""]
    for _, _, _, d, wrong in ranked[:WORST_N]:
        out.append(f"- **{d['id']}** ({d['type_expected']}, {d['status']}, {len(wrong)}/{len(d['fields'])} wrong)")
        for f in wrong:
            out.append(f"  - `{f['name']}`: expected `{_cell(f['expected'])}`, got `{_cell(f['actual'])}`")
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.report")
    ap.add_argument("files", nargs="*", type=Path, help="results files (default: every evals/results/*.json)")
    ap.add_argument("--md", type=Path, help="also write the report to this file")
    args = ap.parse_args(argv)
    files = args.files or sorted(RESULTS_DIR.glob("*.json"))
    if not files:
        print("no results files found; run `make eval-replay` first", file=sys.stderr)
        return 1
    parts = []
    for f in files:
        try:
            results = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"cannot read {f}: {exc}", file=sys.stderr)
            return 1
        parts.append(render(results, title=f"Docsift eval report: {Path(f).name}"))
    text = "\n\n".join(parts)
    print(text)
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
