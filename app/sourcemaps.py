"""Recover original frontend files embedded in explicitly published source maps.

This module does not guess private server paths or access backend files. It only
parses source maps that are referenced by fetched frontend assets or supplied inline.
"""
import base64
import json
import posixpath
import re
from urllib.parse import unquote_to_bytes, urlsplit

_DATA_URI = re.compile(r"^data:([^,]*?),(.*)$", re.I | re.S)


def _safe_name(name: str) -> str:
    name = (name or "source.js").replace("\\", "/")
    # Remove virtual URL schemes (webpack://, vite://, etc.) without trusting paths.
    name = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", name)
    name = name.lstrip("/")
    parts = []
    for part in name.split("/"):
        if part in ("", ".", ".."):
            continue
        part = re.sub(r"[^A-Za-z0-9._@+-]", "_", part)
        if part:
            parts.append(part[:160])
    return "/".join(parts[-12:]) or "source.js"


def decode_data_uri(uri: str):
    m = _DATA_URI.match(uri)
    if not m:
        return None
    meta, payload = m.groups()
    try:
        return base64.b64decode(payload) if ";base64" in meta.lower() else unquote_to_bytes(payload)
    except Exception:
        return None


def _walk_map(obj, prefix=""):
    """Yield (source path, source content) from regular and indexed source maps."""
    if not isinstance(obj, dict):
        return
    if isinstance(obj.get("sections"), list):
        for section in obj["sections"]:
            if isinstance(section, dict):
                yield from _walk_map(section.get("map"), prefix)
        return
    sources = obj.get("sources") or []
    contents = obj.get("sourcesContent") or []
    root = obj.get("sourceRoot") or ""
    for i, source in enumerate(sources):
        if i >= len(contents) or contents[i] is None:
            continue
        path = posixpath.join(root, str(source)) if root else str(source)
        yield _safe_name(posixpath.normpath(path)), str(contents[i]).encode("utf-8", "replace")


def recover_source_map(blob: bytes, host: str, bundle_url: str, max_file: int, remaining: int):
    """Return safe recovered files and compact map metadata."""
    try:
        obj = json.loads(blob.decode("utf-8-sig"))
    except Exception:
        return {}, {"status": "invalid_map", "sources": 0}
    files, skipped = {}, 0
    bundle_key = re.sub(r"[^A-Za-z0-9._-]", "_", urlsplit(bundle_url).path.rsplit("/", 1)[-1] or "bundle")[:80]
    for path, data in _walk_map(obj):
        if len(data) > max_file or len(data) > remaining:
            skipped += 1
            continue
        key = f"_recovered_sources/{host}/{bundle_key}/{path}"
        # Avoid overwriting when multiple source entries have the same basename/path.
        if key in files:
            stem, ext = posixpath.splitext(key)
            key = f"{stem}-{len(files)}{ext}"
        files[key] = data
        remaining -= len(data)
    return files, {"status": "recovered" if files else "no_embedded_sources", "sources": len(files), "skipped_by_size": skipped}
