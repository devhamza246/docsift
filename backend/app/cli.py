"""Maintenance commands: `python -m app.cli reset-demo [--force]` and
`python -m app.cli export-corrections [--out PATH] [--files-dir DIR]`.

Neither command logs or prints document names or contents; only counts.
"""

import argparse
import json
import logging
import os
import re
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings
from app.db import session_scope
from app.models import Correction, Document, Extraction
from app.schemas.registry import OTHER_DETAILS

log = logging.getLogger(__name__)

UPLOAD_PREFIX = "uploads/"
IN_FLIGHT = ("queued", "processing")
# Orphan cleanup skips objects this young: an upload stores its object before committing the row.
ORPHAN_GRACE_S = 300
DEFAULT_EXPORT = Path(__file__).resolve().parents[2] / "evals" / "corrections.jsonl"


@dataclass
class ResetResult:
    documents: int
    objects: int
    orphans: int

    def summary(self) -> str:
        return f"reset: {self.documents} documents, {self.objects} objects, {self.orphans} orphan objects removed"


def _doc_id_of(key: str, prefix: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(key[len(prefix):].split("/", 1)[0])
    except ValueError:
        return None


def reset_demo(
    session: Session, *, force: bool = False, prefix: str = UPLOAD_PREFIX, orphan_grace_s: int | None = None,
    archive_path: Path | str | None = None,
) -> ResetResult:
    """Delete documents (cascading to their rows) and their stored objects; keep spend_days.

    Without `force`, queued/processing documents and their objects are left alone. Objects under
    `prefix` that match no document row are removed as orphans. Corrections of the deleted documents are
    first appended to `archive_path` (default: CORRECTIONS_ARCHIVE_PATH) when one is set; if that write
    fails nothing is deleted. Without an archive, the number of corrections lost is logged.
    """
    if orphan_grace_s is None:
        orphan_grace_s = 0 if force else ORPHAN_GRACE_S
    stmt = select(Document.id)
    if not force:
        stmt = stmt.where(Document.status.not_in(IN_FLIGHT))
    doomed = set(session.scalars(stmt))
    if doomed:
        archive = archive_path if archive_path is not None else get_settings().corrections_archive_path
        if archive:
            archive_corrections(session, doomed, Path(archive))
        else:
            lost = session.scalar(select(func.count()).select_from(Correction).where(Correction.document_id.in_(doomed)))
            if lost:
                log.warning("reset deletes %d corrections; set CORRECTIONS_ARCHIVE_PATH to keep them", lost)
        session.execute(delete(Document).where(Document.id.in_(doomed)))
    session.commit()
    live = set(session.scalars(select(Document.id)))

    cutoff = datetime.now(UTC) - timedelta(seconds=orphan_grace_s)
    gone, orphans = [], []
    for key, modified in storage.list_objects(prefix):
        doc_id = _doc_id_of(key, prefix)
        if doc_id in doomed:
            gone.append(key)
        elif doc_id not in live and modified <= cutoff:
            orphans.append(key)
    storage.delete_keys(gone + orphans)
    return ResetResult(len(doomed), len(gone), len(orphans))


# --- corrections export -------------------------------------------------------

EXPORT_NOTICE = (
    "Each line is a reviewed document. Only `truth` holds values a human corrected; `unverified` is model output "
    "nobody checked. Hand-verify a line (every field) before joining it to the eval set."
)


def default_export() -> Path:
    """evals/corrections.jsonl in a source checkout; ./corrections.jsonl where that is not writable (the image)."""
    evals_dir = Path(__file__).resolve().parents[2] / "evals"
    if evals_dir.is_dir() and os.access(evals_dir, os.W_OK):
        return evals_dir / "corrections.jsonl"
    return Path.cwd() / "corrections.jsonl"


DEFAULT_EXPORT = default_export()


def _plain(cell):
    return cell.get("value") if isinstance(cell, dict) else cell


def _plain_value(cell):
    value = _plain(cell)
    if isinstance(value, list):
        value = [{c: _plain(v) for c, v in row.items()} if isinstance(row, dict) else row for row in value]
    return value


def _safe_filename(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^\w.\- ]", "_", base, flags=re.UNICODE).strip().lstrip(".")
    return base[:120] or "upload"


def _corrected_docs(session: Session, only: set[uuid.UUID] | None = None) -> list[Document]:
    stmt = select(Document).where(Document.id.in_(select(Correction.document_id)))
    if only is not None:
        stmt = stmt.where(Document.id.in_(only))
    return list(session.scalars(stmt.order_by(Document.created_at, Document.id)).all())


def _export_records(session: Session, doc: Document, *, details: bool = True) -> list[str]:
    """One JSON line per corrected document in the file: `truth` = only what a human corrected, `unverified` = the rest."""
    corrections = session.scalars(
        select(Correction).where(Correction.document_id == doc.id).order_by(Correction.at, Correction.id)
    ).all()
    extractions = session.scalars(
        select(Extraction).where(Extraction.document_id == doc.id).order_by(Extraction.position)
    ).all()
    lines = []
    for n, ex in enumerate(extractions or [None]):
        # a correction that names no extraction belongs to the first
        own = [c for c in corrections if (c.extraction_id == ex.id if c.extraction_id and ex else n == 0)]
        if not own:
            continue
        truth: dict = {}
        for c in own:  # the last correction of a field wins
            if isinstance(c.corrected, dict):
                truth[c.field] = _plain_value(c.corrected.get("value"))
        unverified = {
            name: _plain_value(cell) for name, cell in ((ex.fields if ex is not None else None) or {}).items()
            if name not in truth and (details or name != OTHER_DETAILS)
        }
        lines.append(json.dumps({
            "document_id": str(doc.id), "type": (ex.type if ex is not None else None) or doc.type,
            "pages": ex.pages if ex is not None else None, "original_name": doc.original_name,
            "truth": truth, "unverified": unverified, "corrected_fields": sorted({c.field for c in own}),
            **({"other_details_complete": ex.fields[OTHER_DETAILS].get("complete")}
               if details and ex is not None and isinstance((ex.fields or {}).get(OTHER_DETAILS), dict) else {}),
        }, ensure_ascii=False))
    return lines


def _header_line() -> str:
    return json.dumps({"_notice": EXPORT_NOTICE})


def export_corrections(session: Session, out: Path, *, files_dir: Path | None = None) -> tuple[int, int]:
    """Write a notice line, then the JSON lines of each file with corrections, to `out` (overwritten).

    Returns (exported, skipped). With `files_dir`, a document whose original object is missing
    is skipped (not exported) rather than aborting the export.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines, exported, skipped = [], 0, 0
    for doc in _corrected_docs(session):
        if files_dir is not None:
            try:
                data = storage.get(doc.s3_key)
            except Exception:
                skipped += 1
                continue
        lines += _export_records(session, doc)
        exported += 1
        if files_dir is not None:
            dest = Path(files_dir) / str(doc.id) / _safe_filename(doc.original_name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    out.write_text("".join(line + "\n" for line in [_header_line(), *lines]), encoding="utf-8")
    return exported, skipped


def archive_corrections(session: Session, doc_ids: set[uuid.UUID], path: Path) -> int:
    """Append export lines of the given documents to `path` (parent dirs created); returns how many.

    The archive outlives the deletion of the documents, so it leaves out the other details: they can be personal.
    """
    docs = _corrected_docs(session, doc_ids)
    if not docs:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8") as fh:
        if new:
            fh.write(_header_line() + "\n")
        for doc in docs:
            fh.writelines(line + "\n" for line in _export_records(session, doc, details=False))
    return len(docs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    reset = sub.add_parser("reset-demo", help="delete documents and uploads; keep spend history")
    reset.add_argument("--force", action="store_true", help="also delete queued/processing documents")
    exp = sub.add_parser("export-corrections", help="write corrected documents as JSON lines")
    exp.add_argument("--out", type=Path, default=None, help="default: evals/corrections.jsonl, else ./corrections.jsonl")
    exp.add_argument("--files-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.command == "reset-demo":
        if args.force:
            print("WARNING: --force deletes in-flight documents; do not run while jobs are in flight.", file=sys.stderr)
        with session_scope() as session:
            res = reset_demo(session, force=args.force)
        print(res.summary())
        return 0
    with session_scope() as session:
        n, skipped = export_corrections(session, args.out or default_export(), files_dir=args.files_dir)
    if skipped:
        print(f"WARNING: skipped {skipped} documents whose original file is missing.", file=sys.stderr)
    print(f"exported {n} documents")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
