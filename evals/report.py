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
    return {s: [d for d in docs if d.get("source", "synthetic") == s] for s in SOURCES}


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
    rows.append(["Line-item F1 (mean over documents)", *(pct(sum(f1[s]) / len(f1[s])) if f1[s] else "n/a" for s in SOURCES)])
    out += [_table(["", "Synthetic", "Real"], rows), ""]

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
    ok = sum(d["type_pred"] == d["type_expected"] for d in docs)
    rows = [["Classification accuracy", pct(ok / len(docs) if docs else None, f"{ok}/{len(docs)}")]]
    with_ext = [d for d in docs if d["status"] not in ("failed", "unsupported")]
    esc = sum(d["escalated"] for d in with_ext)
    rows.append(["Escalation rate (documents with an extraction)", pct(esc / len(with_ext) if with_ext else None, f"{esc}/{len(with_ext)}")])
    text_ext = [d for d in with_ext if d["path"] == "text"]
    esc_t = sum(d["escalated"] for d in text_ext)
    rows.append(["Escalation rate (text path only; scans go straight to Sonnet)", pct(esc_t / len(text_ext) if text_ext else None, f"{esc_t}/{len(text_ext)}")])
    out += [_table(["Metric", "Value"], rows), ""]
    counts = Counter(d["status"] for d in docs)
    out += [_table(["Status", "Documents"], [[k, str(v)] for k, v in sorted(counts.items())]) if counts else "_no documents_", ""]

    out += ["## Cost and latency by path", "",
            "Cost is computed from recorded token counts at the pricing table in the repo (replay mode spends nothing). "
            "Percentiles are nearest-rank. Latency is the sum of LLM call latencies per document.", ""]
    rows = []
    for path in ("text", "vision", "all"):
        sel = [d for d in docs if path == "all" or d["path"] == path]
        if not sel:
            rows.append([path, "0", "n/a", "n/a", "n/a", "n/a", "n/a"])
            continue
        cost = [Decimal(d["cost_usd"]) for d in sel]
        lat = [d["latency_ms"] for d in sel]
        rows.append([path, str(len(sel)), _money(sum(cost) / len(cost)), _money(percentile(cost, 50)), _money(percentile(cost, 95)),
                     f"{percentile(lat, 50)} ms", f"{percentile(lat, 95)} ms"])
    out += [_table(["Path", "Docs", "Cost mean", "Cost p50", "Cost p95", "Latency p50", "Latency p95"], rows), ""]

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
