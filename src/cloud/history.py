"""Persistent run history and deduplication state for cloud runs."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from src.editorial.models import canonical_topic_url

SCHEMA_VERSION = 1


def _empty_history() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "runs": []}


def normalize_url(url: str) -> str:
    """Normalize HTTP(S) URLs consistently for cross-run deduplication."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        canon = canonical_topic_url(raw)
    except ValueError:
        return raw.rstrip("/").casefold()
    parts = urlsplit(canon)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def load_history(path: Path) -> dict[str, Any]:
    """Load cloud run history JSON, returning an empty schema if missing."""
    history_path = Path(path)
    if not history_path.exists():
        return _empty_history()
    raw = json.loads(history_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("runs"), list):
        raise ValueError(f"invalid cloud history schema in {history_path}")
    return {
        "schema_version": int(raw.get("schema_version", SCHEMA_VERSION)),
        "runs": list(raw["runs"]),
    }


def record_run(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Atomically append a run entry to cloud history JSON and return updated state."""
    if not isinstance(entry, dict):
        raise ValueError("history entry must be a dict")
    history_path = Path(path)
    history = load_history(history_path)
    history["runs"].append(dict(entry))

    history_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(history, ensure_ascii=False, indent=2) + "\n"

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=history_path.parent,
            prefix=f".{history_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, history_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return history


def known_entries(history: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Extract normalized seen URLs and lowercase titles from history."""
    urls: set[str] = set()
    titles: set[str] = set()
    runs = history.get("runs", []) if isinstance(history, dict) else []
    for run in runs:
        if not isinstance(run, dict):
            continue
        url = normalize_url(str(run.get("url") or ""))
        if url:
            urls.add(url)
        title = str(run.get("title") or "").strip().casefold()
        if title:
            titles.add(title)
    return urls, titles
