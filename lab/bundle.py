"""Bundle v1: an immutable, content-hashed directory of evidence.

The bundle hash is sha256 of CHECKSUMS. COMPLETE is written last, after the atomic rename, so a
crashed or aborted run never looks finished.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable

BUNDLE_VERSION = 1
LOG_CAP_BYTES = 20 * 1024 * 1024
MARKERS = {"CHECKSUMS", "COMPLETE"}


class BundleError(ValueError):
    pass


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def append_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as sink:
        for row in rows:
            sink.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def copy_logs(src: Path, dst: Path) -> None:
    """Copy server logs, keeping each file's tail so the total stays under the cap."""
    logs = sorted(src.glob("*.log"))
    dst.mkdir(exist_ok=True)
    for log in logs:
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - LOG_CAP_BYTES // len(logs)))
            (dst / log.name).write_bytes(handle.read())


def _files(root: Path) -> list[str]:
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p.relative_to(root).as_posix() not in MARKERS
    )


def finalize(tmp: Path) -> Path:
    """Checksum `tmp`, rename it to bundle-<hash>/ beside itself, then mark it COMPLETE."""
    lines = "".join(f"{file_sha256(tmp / name)}  {name}\n" for name in _files(tmp))
    (tmp / "CHECKSUMS").write_bytes(lines.encode("utf-8"))
    digest = hashlib.sha256(lines.encode("utf-8")).hexdigest()
    final = tmp.parent / f"bundle-{digest}"
    os.rename(tmp, final)
    (final / "COMPLETE").write_text(digest + "\n", encoding="utf-8")
    return final


def verify(root: Path) -> str:
    """Return the bundle hash, or raise when the content does not match CHECKSUMS exactly."""
    for marker in MARKERS:
        if not (root / marker).is_file():
            raise BundleError(f"missing {marker}")
    raw = (root / "CHECKSUMS").read_bytes()
    listed: dict[str, str] = {}
    for line in raw.decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    present = _files(root)
    if sorted(listed) != present:
        raise BundleError(f"files differ from CHECKSUMS: {sorted(set(listed) ^ set(present))}")
    for name in present:
        if file_sha256(root / name) != listed[name]:
            raise BundleError(f"checksum mismatch: {name}")
    return hashlib.sha256(raw).hexdigest()
