"""Shared, device-neutral artifact verification helpers."""
from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_verified(path: Path, expected_sha256: str) -> bytes:
    """Read a stock input and fail closed on a hash mismatch."""
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"required stock artifact not found: {path}") from exc
    actual = sha256_bytes(data)
    if actual != expected_sha256:
        raise ValueError(f"SHA-256 mismatch {path}: got {actual}, expected {expected_sha256}")
    return data


def replace_once(data: bytes, old: bytes, new: bytes) -> bytes:
    if data.count(old) != 1:
        raise ValueError(f"expected exactly one {old[:60]!r}, found {data.count(old)}")
    return data.replace(old, new, 1)
