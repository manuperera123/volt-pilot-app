"""Validated, tenant-isolated project uploads."""
from __future__ import annotations

import os
import uuid
from pathlib import Path


ALLOWED_SUFFIXES = {".pscx", ".psim", ".psc", ".xml", ".json", ".zip"}
DEFAULT_MAX_BYTES = 500 * 1024 * 1024


class UploadRejected(ValueError):
    pass


def safe_upload_path(storage_root: str | Path, tenant_id: str, project_id: str, filename: str) -> Path:
    name = Path(filename).name
    if name != filename or name in {".", ".."} or not name:
        raise UploadRejected("invalid upload filename")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise UploadRejected("unsupported project file type")
    root = Path(storage_root).resolve()
    destination_dir = (root / "tenants" / tenant_id / "projects" / project_id).resolve()
    destination_dir.relative_to(root)
    destination_dir.mkdir(parents=True, exist_ok=True)
    return destination_dir / f"{uuid.uuid4().hex}_{name}"


def save_upload(
    storage_root: str | Path,
    tenant_id: str,
    project_id: str,
    filename: str,
    chunks: list[bytes],
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> Path:
    destination = safe_upload_path(storage_root, tenant_id, project_id, filename)
    size = sum(len(chunk) for chunk in chunks)
    if size > max_bytes:
        raise UploadRejected("upload exceeds configured size limit")
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        with temporary.open("wb") as stream:
            for chunk in chunks:
                stream.write(chunk)
        os.replace(temporary, destination)
        return destination
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise UploadRejected("upload could not be stored") from error
