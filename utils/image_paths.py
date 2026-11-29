# utils/image_paths.py — SPEC-20: the single policy for "may this process read or
# display this local path?". Neutral: no GTK, no ui/ imports.
#
# Extracted from ui/views/event_cards.py (LOW-7) so the render pipeline
# and the Pango viewer share ONE implementation. Threat model unchanged
# from LOW-7: resolve symlinks (realpath) BEFORE the containment check, so
# a link inside an allowed root that points outside it is refused.

from __future__ import annotations

import base64
import os

from utils.config import get_env

_ALLOWED_ROOTS_FALLBACK = (os.path.expanduser("~"), "/tmp")

# SPEC-20 / SPEC-68 §2.4: the ONE definition of the image display rule —
# extension → MIME, and the 8 MiB cap. render/html.py's fence renderer and
# agent/llm/images.py's wire reader both go through read_image_data_uri(),
# so the policy cannot drift between the chat surface and the model.
_IMAGE_EXTS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB — a 6 MB PNG ≈ 8 MB base64 body


def get_allowed_roots() -> tuple[str, ...]:
    """Active project root (DEVELCAKES_ACTIVE_PROJECT_PATH; old CRABCAKES_ via
    get_env) plus home and /tmp. Mirrors LOW-7's tuple exactly."""
    roots: list[str] = []
    project = (get_env("ACTIVE_PROJECT_PATH") or "").strip()
    if project:
        roots.append(project)
    roots.extend(_ALLOWED_ROOTS_FALLBACK)
    return tuple(roots)


def is_path_in_allowed_roots(file_path: str) -> bool:
    """True if realpath(file_path) is under one of get_allowed_roots()."""
    try:
        resolved = os.path.realpath(file_path)
    except OSError:
        return False
    for root in get_allowed_roots():
        try:
            root_resolved = os.path.realpath(root)
        except OSError:
            continue
        try:
            if os.path.commonpath([resolved, root_resolved]) == root_resolved:
                return True
        except ValueError:
            continue
    return False


def read_image_data_uri(path: str, *, max_bytes: int | None = None) -> str | None:
    """SPEC-20 / SPEC-68 §2.4: resolve a fence-supplied path to an inline `data:` URI.

    Returns None (the caller drops the segment) when the path is empty, not a
    regular file, outside the LOW-7 allowed roots, has a non-image extension,
    or exceeds the size cap (default `_MAX_IMAGE_BYTES`). NEVER raises —
    fail-closed on any error.

    This is the single implementation shared by the display path
    (render/html.py's fence renderer) and the model wire path
    (agent/llm/images.py), so the two cannot drift apart. `max_bytes` exists
    only so the display path can pass its own module-level cap through
    (existing tests patch it there); callers that do not care use the default.
    """
    try:
        if not path:
            return None
        candidate = os.path.expanduser(path.strip())
        if not is_path_in_allowed_roots(candidate):
            return None
        if not os.path.isfile(candidate):
            return None
        ext = os.path.splitext(candidate)[1].lower()
        mime = _IMAGE_EXTS.get(ext)
        if mime is None:
            return None
        cap = _MAX_IMAGE_BYTES if max_bytes is None else max_bytes
        if os.path.getsize(candidate) > cap:
            return None
        with open(candidate, "rb") as fh:
            raw = fh.read()
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    except Exception:  # noqa: BLE001 — fail-closed: a broken image must never break a message
        return None
