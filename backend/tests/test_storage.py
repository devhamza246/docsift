import uuid

import pytest
from dbutil import unavailable

from app import storage


@pytest.fixture
def prefix():
    try:
        storage.ensure_bucket()
    except Exception as exc:
        unavailable(f"minio unavailable: {exc}")
    p = f"test-{uuid.uuid4().hex}/"
    yield p
    storage.delete_prefix(p)


def test_storage_roundtrip(prefix):
    storage.put(prefix + "a.bin", b"\x00hello\xff")
    assert storage.get(prefix + "a.bin") == b"\x00hello\xff"


def test_delete_prefix_removes_only_prefix(prefix):
    storage.put(prefix + "d1/a", b"1")
    storage.put(prefix + "d1/b", b"2")
    storage.put(prefix + "d2/a", b"3")
    assert storage.delete_prefix(prefix + "d1/") == 2
    assert storage.get(prefix + "d2/a") == b"3"
    with pytest.raises(Exception):
        storage.get(prefix + "d1/a")
