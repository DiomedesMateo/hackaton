"""Simple SHA-256 disk cache for external API JSON payloads and downloaded PDFs."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from app.config import settings

_SAFE_NAMESPACE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


class DocumentCache:
    """Local filesystem cache backed by SHA-256 content-addressed keys."""

    def __init__(
        self,
        *,
        api_cache_dir: Optional[Path] = None,
        pdf_cache_dir: Optional[Path] = None,
    ) -> None:
        self.api_cache_dir = Path(api_cache_dir) if api_cache_dir is not None else settings.api_cache_dir
        self.pdf_cache_dir = Path(pdf_cache_dir) if pdf_cache_dir is not None else settings.pdf_cache_dir

    @staticmethod
    def _hash_key(raw_key: str) -> str:
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    @staticmethod
    def _sanitize_namespace(namespace: str) -> str:
        sanitized = _SAFE_NAMESPACE_RE.sub("_", namespace.strip()).strip("_")
        return sanitized or "default"

    def _json_path(self, namespace: str, key: str, *, create: bool = False) -> Path:
        ns_dir = self.api_cache_dir / self._sanitize_namespace(namespace)
        if create:
            ns_dir.mkdir(parents=True, exist_ok=True)
        digest = self._hash_key(key.strip())
        return ns_dir / f"{digest}.json"

    def _pdf_path(self, identifier: str, *, create: bool = False) -> Path:
        if create:
            self.pdf_cache_dir.mkdir(parents=True, exist_ok=True)
        digest = self._hash_key(identifier.strip().lower())
        return self.pdf_cache_dir / f"{digest}.pdf"

    def get_json(self, namespace: str, key: str) -> Optional[Any]:
        """Return cached JSON payload for `(namespace, key)`, or None on cache miss."""
        path = self._json_path(namespace, key, create=False)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def set_json(self, namespace: str, key: str, data: Any) -> Path:
        """Atomically persist a JSON-serializable payload under `(namespace, key)`."""
        path = self._json_path(namespace, key, create=True)
        tmp_path = path.with_suffix(".json.tmp")
        serialized = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path.write_text(serialized, encoding="utf-8")
        os.replace(tmp_path, path)
        return path

    def get_pdf_path(self, identifier: str) -> Optional[Path]:
        """Return path to a cached PDF if present and non-empty, otherwise None."""
        path = self._pdf_path(identifier, create=False)
        if path.is_file() and path.stat().st_size > 0:
            return path
        return None

    def save_pdf_bytes(self, identifier: str, content: bytes) -> Path:
        """Atomically save raw PDF bytes to disk cache and return the saved path."""
        if not content:
            raise ValueError("Cannot cache empty PDF bytes.")
        path = self._pdf_path(identifier, create=True)
        tmp_path = path.with_suffix(".pdf.tmp")
        tmp_path.write_bytes(content)
        os.replace(tmp_path, path)
        return path


document_cache = DocumentCache()
