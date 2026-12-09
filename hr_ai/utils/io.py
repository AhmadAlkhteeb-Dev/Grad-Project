"""Filesystem helpers for project-relative paths and safe file writes."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd


def resolve_path(path: str | Path, project_root: Path) -> Path:
    """Resolve a configured path relative to the project root when needed.

    Args:
        path: Absolute path or path configured relative to the project root.
        project_root: Root directory of the project.
    """
    configured_path = Path(path).expanduser()
    if configured_path.is_absolute():
        return configured_path.resolve()
    return (project_root / configured_path).resolve()


def atomic_write_bytes(path: str | Path, content: bytes) -> None:
    """Write bytes through a same-directory temporary file and replace atomically.

    Args:
        path: Destination file path.
        content: Complete file contents.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, destination)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: str | Path,
    content: str,
    *,
    encoding: str = "utf-8",
) -> None:
    """Write text safely by replacing the destination after a complete write.

    Args:
        path: Destination file path.
        content: Complete text contents.
        encoding: Text encoding used to serialize the content.
    """
    atomic_write_bytes(path, content.encode(encoding))


def atomic_write_json(path: str | Path, value: Any) -> None:
    """Serialize a JSON value deterministically and write it atomically.

    Args:
        path: Destination file path.
        value: JSON-serializable value.
    """
    serialized = json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )
    atomic_write_text(path, f"{serialized}\n")


def read_json(path: str | Path) -> Any:
    """Read and deserialize a JSON file.

    Args:
        path: JSON file path.
    """
    with Path(path).open("r", encoding="utf-8") as json_file:
        return json.load(json_file)


def sha256_file(path: str | Path) -> str:
    """Return the SHA-256 hexadecimal digest of a file's contents.

    Args:
        path: File to hash.
    """
    digest = hashlib.sha256()
    with Path(path).open("rb") as input_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def atomic_write_parquet(frame: pd.DataFrame, path: str | Path) -> None:
    """Write a parquet dataframe through an atomic same-directory replacement.

    Args:
        frame: Dataframe to serialize.
        path: Destination parquet path.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=destination.parent, prefix=f".{destination.stem}.",
            suffix=".parquet", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        frame.to_parquet(temporary_path, engine="pyarrow", index=True)
        with temporary_path.open("rb+") as parquet_file:
            os.fsync(parquet_file.fileno())
        os.replace(temporary_path, destination)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise