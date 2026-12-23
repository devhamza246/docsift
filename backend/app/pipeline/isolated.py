"""The functions of `text.py`, run in a child process with a time and memory limit.

Uploads are untrusted: a few KB of PDF can keep the renderer busy for hours, and a parser bug runs with the
privileges of whoever calls it. The child gets no secrets in its environment and is killed when it takes too long.
A plain subprocess, not multiprocessing: Celery's pool processes are daemonic and may not start children that way.
"""

import json
import os
import resource
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from app.pipeline import text
from app.pipeline.text import PageText, UnreadableDocument

TIMEOUT_S = 20.0
MEMORY_BYTES = 600 * 1024 * 1024  # address space; the containers that parse documents have 768 MB
EXIT_UNREADABLE = 3
MSG_TOO_SLOW = "The document took too long to read."
MSG_UNREADABLE = "The document could not be read."

_ROOT = str(Path(__file__).resolve().parents[2])  # the directory that holds the `app` package
_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PYTHONDONTWRITEBYTECODE")


def child_env() -> dict[str, str]:
    """An allow-list, so database, storage and API credentials never reach the parser."""
    return {**{k: os.environ[k] for k in _ENV_KEYS if k in os.environ}, "PYTHONPATH": _ROOT}


def _run(op: str, data: bytes, timeout_s: float | None = None, **kwargs) -> bytes:
    limit = TIMEOUT_S if timeout_s is None else timeout_s
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.pipeline.isolated", op, json.dumps(kwargs), str(limit)],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=limit, env=child_env(),
        )
    except subprocess.TimeoutExpired:
        raise UnreadableDocument(MSG_TOO_SLOW) from None
    if proc.returncode == EXIT_UNREADABLE:
        raise UnreadableDocument(proc.stdout.decode("utf-8", "replace"))
    if proc.returncode != 0:  # crashed, or hit the memory limit
        raise UnreadableDocument(MSG_UNREADABLE)
    return proc.stdout


def page_count(data: bytes, *, timeout_s: float | None = None) -> int:
    return int(_run("page_count", data, timeout_s))


def extract_pages(data: bytes) -> list[PageText]:
    return [PageText(**p) for p in json.loads(_run("extract_pages", data))]


def render_page_png(data: bytes, index: int, dpi: int = 110) -> bytes:
    return _run("render_page_png", data, index=index, dpi=dpi)


def _child(op: str, kwargs: dict, limit_s: float) -> int:
    cpu = int(limit_s) + 5  # ends the child even if the parent was killed and cannot enforce the timeout
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    data = sys.stdin.buffer.read()
    try:
        if op == "page_count":
            out = str(text.page_count(data)).encode()
        elif op == "extract_pages":
            out = json.dumps([asdict(p) for p in text.extract_pages(data)]).encode()
        elif op == "render_page_png":
            out = text.render_page_png(data, **kwargs)
        else:
            raise ValueError(op)
    except UnreadableDocument as e:
        sys.stdout.buffer.write(e.reason.encode())
        return EXIT_UNREADABLE
    sys.stdout.buffer.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(_child(sys.argv[1], json.loads(sys.argv[2]), float(sys.argv[3])))
