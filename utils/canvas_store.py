# utils/canvas_store.py
# Canvas storage (SPEC-72): project-portable persistence for canvas()
# HTML under <project>/.crabcakes/canvases/<slug>.html.
#
# Manifest:
#   - Reads:  <project>/.crabcakes/canvases/*.html (list/read head only)
#   - Writes: <project>/.crabcakes/canvases/*.html, .gitignore entry
#   - Network: none
#   - Imports: stdlib + utils.feed_store gitignore helper (same layer)
#   - No GTK, no LLM calls
#
# Orphan unique-tmp files (crash mid-save) are inert litter: they fail
# CANVAS_FILENAME_RE + the .html suffix check and are never listed.
# No reaper in v1 (audit BUG #4 v2).

from __future__ import annotations

import html as _html
import os
import re
import threading

CANVASES_SUBDIR = os.path.join(".crabcakes", "canvases")
_STORE_PREFIX = ".crabcakes/canvases/"
CANVAS_FILENAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\.html\Z")

MAX_CANVAS_BYTES = 512 * 1024
_TITLE_HEAD_BYTES = 4096
_TITLE_MAX_CHARS = 200
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def canvases_dir(project_path: str) -> str:
    """Absolute path of <project>/.crabcakes/canvases (not created)."""
    return os.path.abspath(os.path.join(project_path, CANVASES_SUBDIR))


def _canvases_realdir_inside_project(project_path: str) -> str | None:
    """Realpath of the store dir when it stays inside the project, else None.

    Copy of tool_output_store._store_realdir_inside_project semantics:
    refusal means *escaping*, not *any* symlink — a link to another
    folder inside the project passes (containment is the invariant).
    """
    proj = os.path.realpath(os.path.abspath(project_path))
    store = os.path.realpath(canvases_dir(project_path))
    if store != proj and not store.startswith(proj + os.sep):
        return None
    return store


def _valid_project(project_path) -> bool:
    return isinstance(project_path, str) and bool(project_path)


def _valid_slug(slug) -> bool:
    return isinstance(slug, str) and bool(CANVAS_FILENAME_RE.match(slug + ".html"))


def _slug_title(slug: str) -> str:
    return slug.replace("-", " ").title()


def _extract_title(path: str, slug: str) -> str:
    """Title from the file head (<=4096 bytes); fallback slug-title.

    Never raises. Inner tags stripped post-extract (audit BUG #3 v2,
    cosmetic), entities unescaped, whitespace collapsed, capped 200.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(_TITLE_HEAD_BYTES)
        m = _TITLE_RE.search(head.decode("utf-8", errors="replace"))
        if m:
            text = _TAG_RE.sub(" ", m.group(1))
            text = _html.unescape(text)
            text = " ".join(text.split())
            if text:
                return text[:_TITLE_MAX_CHARS]
    except Exception:
        pass
    return _slug_title(slug)


def save_canvas(project_path: str, slug: str, html: str) -> dict | None:
    """Persist html as <slug>.html atomically. Returns metadata or None.

    Keys: {"slug", "path" (PROJECT-RELATIVE ".crabcakes/canvases/<slug>.html"),
           "bytes", "mtime_ns"} — None on any failure (dir escapes project,
    slug fails CANVAS_FILENAME_RE, final/tmp is a symlink, OSError).
    Write: makedirs -> refuse lexists-symlink final/tmp -> write tmp, flush,
    fsync -> os.replace. On OSError: unlink tmp best-effort, return None.
    Refuses non-str html and empty html (caller checked size already).

    Guard order (normative, audit BUG #3): project check FIRST, slug+types,
    realpath containment, fs work in try/except (OSError, RuntimeError),
    gitignore append LAST in its own try/except OSError: pass.

    Tmp name is unique per write (pid+tid) so concurrent same-slug saves
    never share a path (audit BUG #2).
    """
    if not _valid_project(project_path):
        return None
    if not _valid_slug(slug) or not isinstance(html, str) or not html:
        return None
    store = _canvases_realdir_inside_project(project_path)
    if store is None:
        return None
    data = html.encode("utf-8", errors="replace")
    if len(data) > MAX_CANVAS_BYTES:
        return None
    name = f"{slug}.html"
    tmp = None
    try:
        os.makedirs(store, exist_ok=True)
        final = os.path.join(store, name)
        if os.path.lexists(final) and os.path.realpath(final) != final:
            return None
        tmp = os.path.join(
            store, f".{slug}.{os.getpid()}.{threading.get_ident()}.tmp")
        if os.path.lexists(tmp) and os.path.realpath(tmp) != tmp:
            return None
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
        mtime_ns = os.stat(final).st_mtime_ns
    except (OSError, RuntimeError):
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return None
    # Gitignore LAST, own try — a gitignore failure must never fail a
    # landed save (audit BUG #3a). Called on EVERY successful save
    # (idempotent helper; duplicate-append race accepted, feed precedent).
    try:
        from utils.feed_store import _ensure_gitignore_entry
        _ensure_gitignore_entry(project_path, ".crabcakes/canvases/")
    except OSError:
        pass
    return {
        "slug": slug,
        "path": f"{_STORE_PREFIX}{name}",
        "bytes": len(data),
        "mtime_ns": mtime_ns,
    }


def list_canvases(project_path: str) -> list[dict]:
    """All canvases, newest first. Each: {"slug", "path" (rel), "bytes",
    "mtime_ns", "title"}. Missing dir -> []. Dir escapes project -> [].
    Skips: non-.html names, names failing CANVAS_FILENAME_RE, symlinks
    (lstat), unreadable entries. Sorting: mtime_ns desc, slug asc tiebreak.
    """
    if not _valid_project(project_path):
        return []
    store = _canvases_realdir_inside_project(project_path)
    if store is None or not os.path.isdir(store):
        return []
    out: list[dict] = []
    try:
        names = os.listdir(store)
    except (OSError, RuntimeError):
        return []
    for name in names:
        if not CANVAS_FILENAME_RE.match(name):
            continue
        full = os.path.join(store, name)
        try:
            st = os.lstat(full)
        except (OSError, RuntimeError):
            continue
        # Symlink final refused (lstat): never list through a link.
        import stat as _stat
        if _stat.S_ISLNK(st.st_mode) or not _stat.S_ISREG(st.st_mode):
            continue
        slug = name[:-len(".html")]
        out.append({
            "slug": slug,
            "path": f"{_STORE_PREFIX}{name}",
            "bytes": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "title": _extract_title(full, slug),
        })
    out.sort(key=lambda m: (-m["mtime_ns"], m["slug"]))
    return out


def read_canvas(project_path: str, slug: str) -> str | None:
    """Full HTML for slug, or None. Refuses bad slug, symlink, dir-escape,
    non-file, size > 512 KiB (re-check — files on disk can exceed what the
    tool would have allowed; never hand an oversized doc to append_live).
    """
    if not _valid_project(project_path) or not _valid_slug(slug):
        return None
    store = _canvases_realdir_inside_project(project_path)
    if store is None:
        return None
    full = os.path.join(store, f"{slug}.html")
    try:
        import stat as _stat
        st = os.lstat(full)
        if _stat.S_ISLNK(st.st_mode) or not _stat.S_ISREG(st.st_mode):
            return None
        if st.st_size > MAX_CANVAS_BYTES:
            return None
        with open(full, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except (OSError, RuntimeError):
        return None
    if len(text.encode("utf-8", errors="replace")) > MAX_CANVAS_BYTES:
        return None
    return text


def delete_canvas(project_path: str, slug: str) -> bool:
    """Unlink <slug>.html. True on success OR already-absent (idempotent —
    a double-click race must not error). False only on real failure
    (bad slug, dir-escape, OSError other than FileNotFoundError).
    Symlink-final refusal pinned (audit BUG #10): lstat first; a symlink
    final is refused (False) for symmetry with save/read — never unlink
    through a swapped-in link.
    """
    if not _valid_project(project_path) or not _valid_slug(slug):
        return False
    store = _canvases_realdir_inside_project(project_path)
    if store is None:
        return False
    full = os.path.join(store, f"{slug}.html")
    try:
        import stat as _stat
        st = os.lstat(full)
        if _stat.S_ISLNK(st.st_mode):
            return False
        os.unlink(full)
    except FileNotFoundError:
        return True
    except (OSError, RuntimeError):
        return False
    return True
