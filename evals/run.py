"""Eval runner: python -m evals.run --mode live|replay [--limit N] [--types a,b] [--ids x,y] [--out PATH]

Runs the real pipeline (`process_document`) over the labelled dataset against a dedicated database
(`docsift_eval`, never the app database) and writes per-document scores, usage, cost and latency.

  replay  ReplayClient over evals/recordings: free, offline, byte-deterministic output.
  live    AnthropicClient wrapped in RecordingClient: REAL MONEY, refreshes the recordings.
"""

import argparse
import hashlib
import json
import secrets
import sys
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings
from app.db import Base
from app.llm.client import AnthropicClient, LLMClient, LLMError, RecordingClient, ReplayClient, estimate_tokens, max_tokens
from app.llm.pricing import cost_usd
from app.models import Document, Extraction, Usage
from app.pipeline.run import process_document
from evals.metrics import details_summary, score_document

EVALS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVALS_DIR.parent / "backend"
DATASET_DIR = EVALS_DIR / "dataset"
REAL_DIR = DATASET_DIR / "real"
RECORDINGS_DIR = EVALS_DIR / "recordings"
RESULTS_DIR = EVALS_DIR / "results"
EVAL_DB = "docsift_eval"
MODELS_FILE = "models.json"  # in the recordings folder: the models that made them
DEFAULT_MAX_USD = 3.00
# Rough per-document spend used ONLY for the pre-run estimate (text: Haiku, sometimes escalated; scan: Sonnet vision).
EST_USD = {"text": 0.005, "vision": 0.03}
UNCAPPED_USD = 1e12


# --- database --------------------------------------------------------------------------------


def eval_database_url() -> URL:
    """The app URL with the database swapped for docsift_eval. Refuses when that IS the app database."""
    app_url = make_url(get_settings().database_url)
    if app_url.database == EVAL_DB:
        raise RuntimeError(f"refusing to run: the app database is already named {EVAL_DB!r}")
    return app_url.set(database=EVAL_DB)


def _ensure_database(url: URL) -> None:
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}).scalar():
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        admin.dispose()


def _migrate(url: URL) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    command.upgrade(cfg, "head")


def _prepare_database():
    url = eval_database_url()
    assert url.database == EVAL_DB
    _ensure_database(url)
    _migrate(url)
    engine = create_engine(url, pool_pre_ping=True)
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with Session(engine) as s:
        assert s.scalar(text("SELECT current_database()")) == EVAL_DB
        s.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        s.commit()
    return engine


@contextmanager
def _eval_settings(models: dict[str, str]):
    """For this process only: no daily spend cap (the eval has its own --max-usd), and the given models."""
    settings = get_settings()
    old = settings.daily_spend_cap_usd, settings.haiku_model, settings.sonnet_model
    settings.daily_spend_cap_usd = UNCAPPED_USD
    settings.haiku_model, settings.sonnet_model = models["haiku"], models["sonnet"]
    try:
        yield settings
    finally:
        settings.daily_spend_cap_usd, settings.haiku_model, settings.sonnet_model = old


def _models(mode: str, recordings_dir: Path, log: Callable[..., None]) -> dict[str, str]:
    """The configured models, or on replay the ones that made the recordings."""
    settings = get_settings()
    configured = {"haiku": settings.haiku_model, "sonnet": settings.sonnet_model}
    path = Path(recordings_dir) / MODELS_FILE
    if mode != "replay" or not path.exists():
        return configured
    recorded = json.loads(path.read_text(encoding="utf-8"))
    for name, model in configured.items():
        if recorded[name] != model:
            log(f"NOTE: replaying {recorded[name]} recordings; the configured {model} is not measured by this run")
    return recorded


# --- dataset ---------------------------------------------------------------------------------


def load_dataset(dataset_dir: Path = DATASET_DIR, real_dir: Path | None = REAL_DIR) -> tuple[list[dict], str]:
    """Manifest entries (with absolute file/truth paths and a forced source) and a hash of the manifests."""
    entries: list[dict] = []
    digest = hashlib.sha256()
    for directory, source in ((dataset_dir, "synthetic"), (real_dir, "real")):
        if directory is None:
            continue
        manifest = Path(directory) / "manifest.json"
        if not manifest.exists():
            continue
        raw = manifest.read_bytes()
        digest.update(source.encode() + b"\0" + raw)
        for e in json.loads(raw):
            entries.append({**e, "source": source, "_file": Path(directory) / e["file"], "_truth": Path(directory) / e["truth"]})
    return entries, digest.hexdigest()


def _select(entries: list[dict], limit: int | None, types: set[str] | None, ids: set[str] | None) -> list[dict]:
    out = [e for e in entries if (not types or e["type"] in types) and (not ids or e["id"] in ids)]
    if limit is None:
        return out
    # round-robin across types, keeping manifest order inside each type, so a limited run is not one type
    queues: dict[str, list[dict]] = {}
    for e in out:
        queues.setdefault(e["type"], []).append(e)
    picked: list[dict] = []
    while len(picked) < limit and any(queues.values()):
        for q in queues.values():
            if q and len(picked) < limit:
                picked.append(q.pop(0))
    order = {e["id"]: i for i, e in enumerate(out)}
    return sorted(picked, key=lambda e: order[e["id"]])


# --- one document ----------------------------------------------------------------------------


class _Tracking:
    """Wraps the client to remember why a call failed (the product hides the reason from users)."""

    def __init__(self, inner: LLMClient):
        self.inner, self.error = inner, None

    def complete(self, **kw):
        try:
            return self.inner.complete(**kw)
        except Exception as exc:
            self.error = str(exc) if isinstance(exc, LLMError) else f"{type(exc).__name__}: {exc}"
            raise


class _Budget:
    """Makes `max_usd` a hard limit: a reply is never allowed to be longer than what is left can pay for.

    When too little is left for a useful reply, the call is refused and `stopped` says so. The run then goes on with
    the documents that the rest still pays for (text costs a tenth of a scan).
    """

    MIN_OUTPUT_TOKENS = 3000  # the longest replies in the last live run were about this long
    EXTRA_INPUT_TOKENS = 1500  # estimate_tokens was up to 900 too low for text

    def __init__(self, inner: AnthropicClient, max_usd: float):
        self.inner, self.left, self.stopped = inner, Decimal(str(max_usd)), None

    def complete(self, **kw):
        model, stage = kw["model"], kw["stage"]
        tokens = estimate_tokens(kw["system"], kw["content"], kw["tool"]) + self.EXTRA_INPUT_TOKENS
        before = cost_usd(model, tokens, 0)
        affordable = int((self.left - before) * 1_000_000 / (cost_usd(model, tokens, 1_000_000) - before))
        if affordable < min(self.MIN_OUTPUT_TOKENS, max_tokens(stage)):
            self._stop()
        self.inner.output_limit = affordable
        try:
            result = self.inner.complete(**kw)
        except LLMError as exc:
            if billed := exc.usage or exc.usage_estimate:
                self.left -= cost_usd(model, *billed)
            if exc.usage and affordable < max_tokens(stage):
                self._stop()  # thinking alone can use up a lowered limit
            raise
        self.left -= cost_usd(model, result.input_tokens, result.output_tokens)
        if result.truncated and affordable < max_tokens(stage):
            self._stop()  # cut by the budget, not by the model's own limit: not a result to keep
        return result

    def _stop(self):
        self.stopped = f"${self.left} left of --max-usd is too little for the next reply"
        raise LLMError(self.stopped, retryable=False)


class _Reuse:
    """Answers from the recordings that still match; only a call without one goes to the paid client."""

    def __init__(self, recordings_dir: Path, inner: LLMClient):
        self.replay, self.inner = ReplayClient(recordings_dir), inner
        self.reused_usd = Decimal(0)

    def complete(self, **kw):
        try:
            result = self.replay.complete(**kw)
            self.reused_usd += cost_usd(kw["model"], result.input_tokens, result.output_tokens)
            return result
        except LLMError:
            return self.inner.complete(**kw)


def _run_one(engine, entry: dict, client: _Tracking, threshold: float) -> dict:
    data = entry["_file"].read_bytes()
    truth = json.loads(entry["_truth"].read_text(encoding="utf-8"))
    key = f"evals/{secrets.token_hex(8)}/{entry['id']}.pdf"
    client.error = None
    storage.put(key, data)
    try:
        with Session(engine) as session:
            doc = Document(
                s3_key=key, sha256=hashlib.sha256(entry["id"].encode() + data).hexdigest(),
                original_name=Path(entry["file"]).name, status="queued",
            )
            session.add(doc)
            session.commit()
            doc_id: uuid.UUID = doc.id
            process_document(doc_id, llm=client, session=session, final_attempt=True)
        with Session(engine) as session:
            doc = session.get(Document, doc_id)
            extraction = session.scalars(select(Extraction).where(Extraction.document_id == doc_id).order_by(Extraction.position)).first()
            usage = session.execute(
                select(
                    func.coalesce(func.sum(Usage.cost_usd), 0), func.coalesce(func.sum(Usage.latency_ms), 0),
                    func.coalesce(func.sum(Usage.input_tokens), 0), func.coalesce(func.sum(Usage.output_tokens), 0),
                ).where(Usage.document_id == doc_id)
            ).one()
            status, doc_type, pages, is_scanned = doc.status, doc.type, doc.pages, doc.is_scanned
            fields = extraction.fields if extraction else None
            model, escalated = (extraction.model, extraction.escalated) if extraction else (None, False)
    finally:
        storage.delete_prefix(key.rsplit("/", 1)[0] + "/")
    scanned = is_scanned if pages is not None else bool(entry.get("scanned"))
    doc_score = score_document(entry["type"], truth, fields, status, threshold)
    cost = Decimal(usage[0])
    return {
        "id": entry["id"],
        "source": entry["source"],
        "type_expected": entry["type"],
        "type_pred": doc_type,
        "status": status,
        "error": client.error if status == "failed" else None,
        "escalated": bool(escalated),
        "model": model,
        "path": "vision" if scanned else "text",
        "fields": [f.to_dict() for f in doc_score.fields],
        "line_item_f1": doc_score.line_item_f1,
        "other_details": details_summary(truth, fields),
        "cost_usd": format(cost, "f"),
        "latency_ms": int(usage[1]),
        "input_tokens": int(usage[2]),
        "output_tokens": int(usage[3]),
    }


# --- the run ---------------------------------------------------------------------------------


def run_eval(
    *, mode: str, recordings_dir: Path = RECORDINGS_DIR, out: Path | None = None, limit: int | None = None,
    types: set[str] | None = None, ids: set[str] | None = None, max_usd: float = DEFAULT_MAX_USD,
    client: LLMClient | None = None, dataset_dir: Path = DATASET_DIR, real_dir: Path | None = REAL_DIR,
    log: Callable[..., None] = print, resume: bool = False, first: list[str] | None = None,
) -> dict:
    """Run the dataset through the pipeline. With `resume`, a live run reuses recordings that still match;
    only new calls count towards `max_usd`. `first` names documents to run before the others.
    `client` overrides the mode's default client (tests)."""
    if mode not in ("live", "replay"):
        raise ValueError(f"unknown mode {mode!r}")
    if limit is not None and limit < 1:
        raise ValueError("limit must be >= 1")
    settings = get_settings()
    entries, manifest_hash = load_dataset(dataset_dir, real_dir)
    selected = _select(entries, limit, types, ids)
    if unknown := set(first or []) - {e["id"] for e in selected}:
        raise ValueError(f"not among the selected documents: {', '.join(sorted(unknown))}")
    order = {doc_id: n for n, doc_id in enumerate(first or [])}
    selected.sort(key=lambda e: order.get(e["id"], len(order)))
    budget: _Budget | None = None
    if client is None:
        if mode == "live":
            if not settings.anthropic_api_key:
                raise SystemExit(_no_key())
            budget = _Budget(AnthropicClient(settings.anthropic_api_key), max_usd)
            client = RecordingClient(budget, recordings_dir)
        else:
            client = ReplayClient(recordings_dir)
    if mode == "live":
        est = sum(EST_USD["vision" if e.get("scanned") else "text"] for e in selected)
        log(f"LIVE run: {len(selected)} documents, rough estimate ${est:.2f} (real money); "
            f"spend cap --max-usd ${max_usd:.2f}; recordings refreshed in {recordings_dir}")
        if resume:
            client = _Reuse(recordings_dir, client)
    models = _models(mode, recordings_dir, log)
    tracked = _Tracking(client)
    results: list[dict] = []
    not_run: list[str] = []
    spent = Decimal(0)
    aborted, reason = False, None
    engine = _prepare_database()

    def build() -> dict:
        res: dict = {
            "mode": mode,
            "models": models,
            "review_threshold": settings.review_threshold,
            "dataset_manifest_sha256": manifest_hash,
            "dataset_size": len(entries),
            "database": EVAL_DB,
            "selection": {"limit": limit, "types": sorted(types) if types else None, "ids": sorted(ids) if ids else None},
            "aborted": aborted,
            "abort_reason": reason,
            "not_run": not_run,
            "missing_recordings": sum(1 for d in results if "no recording" in (d["error"] or "")),
            "cost_usd_total": format(spent, "f"),
            "documents": results,
        }
        if mode == "live":
            res["timestamp"] = datetime.now(UTC).isoformat(timespec="seconds")
            res["max_usd"] = max_usd
        return res

    try:
        with _eval_settings(models):
            for n, entry in enumerate(selected):
                paid = spent - (client.reused_usd if isinstance(client, _Reuse) else 0)
                next_usd = Decimal(str(EST_USD["vision" if entry.get("scanned") else "text"]))
                if mode == "live" and budget is None and n and paid + next_usd > Decimal(str(max_usd)):
                    aborted, reason = True, f"${paid} paid; the next document could exceed --max-usd ${max_usd}"
                    not_run = [e["id"] for e in selected[n:]]
                    log(f"ABORTED: {reason}")
                    break
                if budget is not None:
                    budget.stopped = None
                res = _run_one(engine, entry, tracked, settings.review_threshold)
                if budget is not None and budget.stopped:
                    aborted, reason = True, budget.stopped
                    not_run.append(entry["id"])
                    log(f"[{n + 1}/{len(selected)}] {entry['id']} NOT RUN: {reason}")
                    continue
                results.append(res)
                spent += Decimal(res["cost_usd"])
                log(f"[{n + 1}/{len(selected)}] {res['id']} {res['status']} ${res['cost_usd']}")
        if budget is not None:
            log(f"paid in this run: ${Decimal(str(max_usd)) - budget.left} of at most ${max_usd}")
        failed_calls = [d["id"] for d in results if d["error"]]
        if failed_calls and mode == "live":
            log(f"WARNING: calls failed for {', '.join(failed_calls)}; run again with --resume")
        if mode == "live" and not aborted and not failed_calls and len(results) == len(entries):
            # only a full run: after a partial one, other recordings may still be from an earlier model
            (Path(recordings_dir) / MODELS_FILE).write_text(json.dumps(models, indent=2) + "\n", encoding="utf-8")
    except BaseException as exc:  # incl. Ctrl-C: keep what was done, marked aborted
        aborted, reason = True, f"interrupted by {type(exc).__name__}: {exc}"
        not_run = [e["id"] for e in selected if e["id"] not in {d["id"] for d in results}]
        raise
    finally:
        engine.dispose()
        if out is not None:
            out = Path(out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(build(), indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return build()


def _no_key() -> str:
    msg = "live mode needs ANTHROPIC_API_KEY (set it in the environment or backend/.env); refusing to start."
    print(msg, file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--mode", choices=["live", "replay"], required=True)
    ap.add_argument("--limit", type=int, help="run N documents, spread round-robin across types (writes a .partial.json file)")
    ap.add_argument("--types", help="comma-separated: invoice,receipt,agreement")
    ap.add_argument("--ids", help="comma-separated document ids")
    ap.add_argument("--source", choices=["synthetic", "real"], help="run only one source (writes a .partial.json file)")
    ap.add_argument("--out", type=Path, help="default evals/results/<mode>.json")
    ap.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="live mode spend cap (default 3.00)")
    ap.add_argument("--resume", action="store_true",
                    help="live mode: reuse recordings that still match, pay only for the missing calls")
    ap.add_argument("--first", help="comma-separated ids to run before the others, for when --max-usd stops the run")
    args = ap.parse_args(argv)
    types = {t.strip() for t in args.types.split(",") if t.strip()} if args.types else None
    ids = {t.strip() for t in args.ids.split(",") if t.strip()} if args.ids else None
    if args.mode == "live" and not get_settings().anthropic_api_key:
        raise SystemExit(_no_key())
    if args.limit is not None and args.limit < 1:
        ap.error("--limit must be >= 1")
    if args.source:
        ids = {e["id"] for e in load_dataset()[0] if e["source"] == args.source} & (ids or {e["id"] for e in load_dataset()[0]})
        if not ids:
            ap.error(f"no {args.source} documents found (real documents go in evals/dataset/real/, see evals/README.md)")
    narrowed = bool(args.limit or types or ids)
    # a narrowed run never overwrites the full-run file unless --out says so explicitly
    out = args.out or RESULTS_DIR / f"{args.mode}{'.partial' if narrowed else ''}.json"
    result = run_eval(mode=args.mode, out=out, limit=args.limit, types=types, ids=ids, max_usd=args.max_usd,
                      resume=args.resume, first=args.first.split(",") if args.first else None)
    print(f"wrote {out} ({len(result['documents'])} documents, cost ${result['cost_usd_total']})")
    if result["missing_recordings"]:
        print(f"WARNING: {result['missing_recordings']} documents had no recording and are scored as failed", file=sys.stderr)
    return 3 if result["aborted"] else 0


if __name__ == "__main__":
    sys.exit(main())
