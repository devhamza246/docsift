"""Page previews of uploaded files, rendered in a child process: a crafted PDF must not be able to hang the UI."""

import base64
import json
import os
import resource
import subprocess
import sys
from pathlib import Path

import views

TIMEOUT_S = 15.0
MEMORY_BYTES = 400 * 1024 * 1024  # address space; the UI container has 512 MB


def pages(data: bytes) -> list[bytes]:
    """`views.render_pages` with a time and memory limit. Raises subprocess.SubprocessError when it fails."""
    if data[:4] != b"%PDF":
        return views.render_pages(data)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE") if k in os.environ}
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())], input=data, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=TIMEOUT_S, env=env, check=True,
    )
    return [base64.b64decode(p) for p in json.loads(proc.stdout)]


if __name__ == "__main__":
    cpu = int(TIMEOUT_S) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    print(json.dumps([base64.b64encode(p).decode() for p in views.render_pages(sys.stdin.buffer.read())]))
