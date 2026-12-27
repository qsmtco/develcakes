# SPEC-72: Canvas Storage and Canvases Tab

**Date:** 2026-12-26
**Author:** Supervisor (steelFramedSpecWriter discovery pass)
**Status:** Draft v2 — audit-amended (pre-flight audit `.crabcakes/debugger_audit_spec72.md`: 1 CRITICAL, 2 HIGH, 5 MEDIUM, 4 LOW; amendments folded below)
**Implements:** PM request 2026-12-26 (project-portable canvas storage + Canvases tab with summary cards)
**Depends on:** SPEC-19 (live tier), SPEC-58 (§2c WebKit-only feed), SPEC-71 (§2.5 canvas non-persistence stated as verified fact)
**Target branch:** main

> This spec complies with `docs/ARCHITECTURE.md` §3.21z* (group tools / live
> tier) and the layering in `ui/views/left_panel.py` (view constructs only;
> composition root `ui/window.py` wires callbacks). Storage lives in `utils/`
> (no GTK), rendering in `render/`, the surface in `ui/views/`, wiring in
> `ui/window.py` — the same split the Feed triple already uses.

---

## DISCOVERY (steelFramedSpecWriter Rule 1 — verified against source)

```
DISCOVERY:
- Read agent/group_tools.py canvas() (:334-355) + set_canvas_callback (:36):
  slugify(name, max_len=40); empty→error; html must be str;
  len(html.encode())>512KiB→error; _canvas_cb(session_key, slug, html) →
  ToolResult, unwired→"canvas is not wired". kwargs carry session_key
  AND project_path (injected by execute_tool, agent/tools.py:3266 —
  audit vector H verified; NO tools.py change needed).
  NOTE (audit BUG #5a): slugify TRUNCATES to max_len, so canvas()'s
  `len(slug) > 40` branch is unreachable today — long names silently
  truncate to 40 chars. Unchanged by this spec; §6 corrected.
- Read ui/window.py _canvas (:1392-1432): signature
  _canvas(_session_key, slug, html) — session_key IGNORED today.
  key=f"canvas:{slug}"; main_content.create_chat_tab(key, slug) (focuses if
  exists); surface=chat_render_handler.surface_for_mount(key); None→error.
  surface.clear(); if surface.is_live_enabled() false →
  append_message("agent", sanitize_agent_html(html), agent_name=slug) +
  degraded=True ("opened canvas {slug} (scripts off)"); else
  append_live(html, agent_name=slug, fullbleed=True) → live_id or
  "canvas surface is destroyed". GLib.idle_add(_ui) + done.wait(2.0).
- Read ui/handlers/project_handler.py get_active_project_path() (:622) →
  str|None (self._active_project_path). set_on_project_opened(cb)
  APPENDS to a list (multiple callbacks) (:426); set_on_project_closed(cb)
  (:441). ui/window.py:694 composes open/close lambdas; an ADDITIONAL
  callback is registered at _on_project_opened (:2339, branch invalidation).
- Read ui/views/left_panel.py: open_project_view(feed_tab) (:467) builds
  nested Notebook: page0=FileTree ("File Tree"), page1=feed_box ("Feed");
  close_project_view() (:514) removes pages in REVERSE order via
  nested_nb.get_nth_page(1) for Feed, then loops remove_page(i) reversed,
  unparents notebook, reparents FileTree to picker. set_feed_tab(feed_tab)
  (:459) stores ref before any project opens. _feed_tab/_projects_nested_
  notebook/_is_project_view_open guards at :125-128.
- Read ui/views/feed_tab.py attach_html_surface(on_action) (:197): idempotent,
  None when WebKit off; set_html_cards(list) (:256) → surface.set_cards;
  upsert_card/prepend_html_card/remove_card_html (:228-238).
- Read ui/views/feed_surface.py: create_feed_surface(on_action, *,
  is_near_bottom=None, on_load_finished=None) (:219) → FeedSurface|None.
  FeedSurface.__init__(on_action, *, is_near_bottom, on_load_finished):
  registers script handler "feed", connects detailed signal only,
  managers to_json(0); JS starts OFF, enabled ONLY by LiveGuard attach
  (_on_live_guard_compiled, fail-closed). set_cards(cards) (:349): cards
  oldest-first, epoch++ first. _on_script_message (:731): to_json(0) →
  json.loads; non-dict drop; scroll_state special; else requires str
  action+card_id then _on_action(card_id, action) wrapped in try/except.
  Internal state: _order:list[str], _cards:dict, _html:dict,
  _fragments() renders each card via render_feed_card.
- Read render/feed_html.py: render_feed_card(card, *, revealed=False,
  context_open=False) (:409) → '<article class="feed-card ..." data-card-id=
  "{card_id}">header+body+footer+actions+context</article>'; all text
  escaped via _esc (html.escape). render_feed_document(fragments) (:445):
  full doc, empty→_EMPTY, + FEED_SCRIPT. FEED_SCRIPT (:164): delegated
  click on button[data-feed-action], posts {action, card_id} to
  window.webkit.messageHandlers.feed; copy button adds .copied for 1200ms.
  FEED_CSS (:42): .feed-card base + per-type accent classes
  (.feed-card-git/-diff/-agent/-system/-audit/-file-new/-file-del).
  CARD body capped by FEED_RENDERED_BODY_LIMIT=2000 (:20).
- Read models/feed_card.py (via feed_html imports): FeedCardData fields
  (card_type, source, title, body, author, timestamp, project_name,
  file_path, metadata, card_id, seq_num, accepted). metadata keys used by
  feed: needs_approval, project_path. No dedicated canvas-card type exists.
- Read utils/project_awareness.py get_crabcakes_dir(project_path) (:104) →
  os.path.join(project_path, ".crabcakes"); _ensure_crabcakes_dir (:109)
  raises RuntimeError if .crabcakes is a FILE.
- Read utils/tool_output_store.py (SPEC-48): offload_tool_output(
  project_path, tool_name, content) → dict{path,bytes,lines,preview}|None;
  read_tool_output(project_path, rel_path, *, line=1, max_lines=200,
  max_bytes=16384) → dict. Storage: <project>/.crabcakes/tool-outputs/;
  write pattern: makedirs(exist_ok) → refuse lexists-symlink final/tmp →
  open(tmp,"wb")+fsync → os.replace; symlink dir escape refused via
  _store_realdir_inside_project (realpath containment). Read: _miss dict
  on failure, tmp cleanup best-effort. THIS is the pattern to copy.
- Read utils/feed_store.py: _atomic_write_text(path, content) (:115) →
  .tmp+os.replace+chmod 0o644, OSError propagates; _atomic_write_json
  (:89) 0o600. _ensure_gitignore_entry(project_path, entry) (:127):
  appends whole-line entry to <project>/.gitignore atomically;
  callers pass ".crabcakes/feed.json" etc. _feed_pref/_prefs pattern.
  get_config_dir() is in utils/config.py (app-owned) — NOT used here
  (canvases are project-portable per PM request).
- Read utils/project_memory.py slugify(name: object, max_len: int = 40)
  → str: lowercases, [^a-z0-9-]+→"-", collapse "--", strip "-", truncate
  to max_len+strip. group_tools.canvas already slugifies with this.
- Read ui/handlers/feed_handler.py: set_feed_tab(feed_tab) (:212) attaches
  surface via feed_tab.attach_html_surface(self.on_feed_action);
  on_feed_action(card_id, action) (:1127): unknown card/action ignored;
  "open" resolves (metadata.project_path or _project_paths[project_name])
  + card.file_path → self._on_open_source(project_path, file_path).
  ui/feed/load.py FeedLoadMixin.on_project_opened(name, path) (:11):
  clears prev project, _project_paths[name]=path, background load thread,
  sets card.metadata["project_path"]=path per card. ui/window.py:686-697
  calls open_project_view(self._feed_tab) BEFORE feed_handler.on_project_opened.
- Architecture owner: canvas tab lifecycle = ui/windows _canvas closure +
  MainContent.create_chat_tab (canvas: key is a conversation key, NOT a
  project). Project storage owner = utils/ pure stores (feed_store,
  tool_output_store). LeftPanel = view only (no handler import — arch guard
  test_views_do_not_import_handlers). Window = composition root.
- Existing patterns to copy:
  (a) tool-output store atomic write + realpath containment
      (utils/tool_output_store.py:28-96);
  (b) feed_store gitignore entry + 0o644 text write;
  (c) FeedTab/FeedSurface/FeedHandler triple (WebKit doc + delegated
      clicks + script handler) for the Canvases list;
  (d) ui/window.py _on_open_source/_on_feed_open_source (:2372/:2386) for
      "open canvas" (resolve project path HERE, keep view path-only);
  (e) create_chat_tab idempotence (focus-if-exists) + surface.clear()
      before append_live (existing _canvas body — DO NOT change semantics).
```

---

## 1. Overview

**Problem.** The `canvas` tool opens an ephemeral notebook tab
(`canvas:<slug>`) whose HTML lives only in that surface's in-memory rows.
Restart, tab close, or app quit loses it. The originating spec
(`docs/specs/SPEC-GROUP-AGENT-TOOLS.md`) explicitly listed “Saving canvas
HTML to disk” out of scope. PM now wants (a) project-portable persistence
and (b) a browsable list in the Projects tab.

**Solution.** Two independent halves, one spec:

1. **Storage** — every successful `canvas()` call also writes the HTML to
   `<project>/.crabcakes/canvases/<slug>.html` via a new pure store
   (`utils/canvas_store.py`) modeled on `tool_output_store`. The existing
   tab-open behavior is unchanged.
2. **Canvases tab** — a third page in the Projects nested Notebook,
   mirroring the Feed triple: pure renderer (`render/canvases_html.py`), a
   WebKit surface reusing `FeedSurface`'s mechanism under a distinct
   handler name, and a view container (`ui/views/canvases_tab.py`) wired by
   window at project open/close. Each entry is a summary card (slug, title,
   size, modified time, open/delete actions); clicking Open replays the
   stored HTML through the **existing** `_canvas` path.

**Scope**

| In | Out |
|---|---|
| Persist every canvas write under the project (atomic, symlink-safe) | Saving canvases to the app config dir (PM: project-portable only) |
| `Canvases` third sub-tab in Projects notebook, visible only with a project open | Canvas *editing* UI (read/replay only; agents rewrite via the tool) |
| Summary cards: slug, derived title, size, mtime, Open/Delete actions | Reopening canvas tabs automatically on app start (list only — user clicks) |
| Replay stored HTML through the existing `_canvas` open path | Changing `_canvas` tab semantics, slug rules, or the 512 KiB cap |
| Project switch/close clears the list | Per-canvas metadata sidecar files (derive from filename + stat) |
| | Wiring SPEC-71 `report_interaction` into canvas (still refused: no session) |

**Architecture principles (ARCHITECTURE.md).**

- `utils/` pure store, imports stdlib only (tool_output_store precedent).
- `render/` pure HTML, no GTK (feed_html precedent).
- `ui/views/` constructs widgets only; window injects callbacks (no
  view→handler import; `test_views_do_not_import_handlers` guard).
- `_canvas` open path is the single canvas-construction site — reuse it,
  do not duplicate `create_chat_tab`/`append_live` logic in the tab.

---

## 2. Changes by File

### 2.1 `utils/canvas_store.py` (NEW, ~180 lines)

Pure filesystem store. Public API (all paths absolute, `project_path`
required — no empty-string fallbacks that write outside a project):

```python
CANVASES_SUBDIR = os.path.join(".crabcakes", "canvases")
CANVAS_FILENAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\.html\Z")

def canvases_dir(project_path: str) -> str:
    """Absolute path of <project>/.crabcakes/canvases (not created)."""
    return os.path.abspath(os.path.join(project_path, CANVASES_SUBDIR))

def _canvases_realdir_inside_project(project_path: str) -> str | None:
    """Realpath of the store dir when it stays inside the project, else None.
    Copy of tool_output_store._store_realdir_inside_project semantics."""

def save_canvas(project_path: str, slug: str, html: str) -> dict | None:
    """Persist html as <slug>.html atomically. Returns metadata or None.

    Keys: {"slug", "path" (PROJECT-RELATIVE ".crabcakes/canvases/<slug>.html"),
           "bytes", "mtime_ns"} — None on any failure (dir escapes project,
    slug fails CANVAS_FILENAME_RE, final/tmp is a symlink, OSError).
    Write: makedirs → refuse lexists-symlink final/tmp → write tmp, flush,
    fsync → os.replace. On OSError: unlink tmp best-effort, return None.
    Refuses non-str html and empty html (caller checked size already)."""

def list_canvases(project_path: str) -> list[dict]:
    """All canvases, newest first. Each: {"slug", "path" (rel), "bytes",
    "mtime_ns", "title"}. Missing dir → []. Dir escapes project → [].
    Skips: non-.html names, names failing CANVAS_FILENAME_RE, symlinks
    (lstat), unreadable entries. Sorting: mtime_ns desc, slug asc tiebreak.
    "title" (audit BUG #8): extracted from the file head (first 4096 bytes,
    <title>…</title> regex, html.unescaped, whitespace-collapsed, capped
    200 chars); fallback = slug with '-'→' ' title-cased. Extraction reads
    at most 4096 bytes per file and NEVER raises (any failure → fallback)."""

def read_canvas(project_path: str, slug: str) -> str | None:
    """Full HTML for slug, or None. Refuses bad slug, symlink, dir-escape,
    non-file, size > 512 KiB (re-check — files on disk can exceed what the
    tool would have allowed; never hand an oversized doc to append_live)."""

def delete_canvas(project_path: str, slug: str) -> bool:
    """Unlink <slug>.html. True on success OR already-absent (idempotent —
    a double-click race must not error). False only on real failure
    (bad slug, dir-escape, OSError other than FileNotFoundError).
    Symlink-final refusal pinned (audit BUG #10): lstat first; a symlink
    final is refused (False) for symmetry with save/read — never unlink
    through a swapped-in link."""
```

**Exceptions (audit BUG #3 — guard order NORMATIVE).** Every public
function applies this exact order and never raises for expected
conditions (return `None`/`[]`/`False`):

1. `if not isinstance(project_path, str) or not project_path: return <fail>`
   — FIRST, before any path math (`os.path.abspath("")` resolves to cwd;
   `abspath(None)` raises TypeError — both executed).
2. Slug check (`CANVAS_FILENAME_RE` on `slug + ".html"`) + type checks
   (`html` must be non-empty `str` for save).
3. Realpath containment (`_canvases_realdir_inside_project`).
   Containment invariant: a symlink resolving to *another folder inside*
   the project PASSES (tool_output_store precedent, executed) — refusal
   means *escaping*, not *any* symlink.
4. Filesystem work inside `try/except (OSError, RuntimeError)` (the
   RuntimeError arm covers `.crabcakes` existing as a regular file via
   `_ensure_crabcakes_dir`); tmp cleanup best-effort, then fail value.
5. Gitignore append LAST, in its **own** `try/except OSError: pass` —
   a gitignore failure must never fail a landed save (audit BUG #3a:
   `_ensure_gitignore_entry` → `_atomic_write_text` raises OSError on
   unwritable `.gitignore`).

**Write pattern (audit BUG #2 — unique tmp REQUIRED).** The copied
tool_output_store pattern loses collision-freedom if the tmp name is
fixed: offload tmp names are digest-unique, but `.<slug>.html.tmp` is
shared per slug, so two concurrent same-slug saves truncate/interleave
each other. Pin: tmp name = `f".{slug}.{os.getpid()}.{threading.get_ident()}.tmp"`
inside the store dir; keep the lexists-symlink refusal on BOTH final and
tmp; fsync then `os.replace`. Two concurrent saves then never share a
path — last replace wins, no torn file, no FileNotFoundError loser.

**Gitignore (audit BUG #6).** Call `_ensure_gitignore_entry` on EVERY
successful save (the helper is whole-line idempotent; no once-flag —
the "first successful save" wording is dropped). The residual
read-modify-write race (duplicate line, or a lost duplicate-check under
the fixed `.tmp` name in `_atomic_write_text`) is ACCEPTED per the
feed precedent, which documents the same exposure for all its callers.
Per-entry `.crabcakes/canvases/` matches this repo's per-file feed
entries (`.crabcakes/feed.json`) alongside the wholesale `.crabcakes/`
ignore. Importing the private helper is acceptable (same `utils/`
layer, no import cycle — feed_store imports nothing from canvas_store).

### 2.2 `agent/group_tools.py` — `canvas()` (:334)

Add `project_path` kwarg (execute_tool already injects it —
`agent/tools.py:3266`, audit vector H verified; **no tools.py change**;
`kwargs.get("project_path") or ""` works as written, and the other
injected kwargs `approval_callback`/`scratch_dir` are ignored):

```python
def canvas(name, html, **kwargs):
    project_path = kwargs.get("project_path") or ""
    ...existing slug/size checks unchanged...
    if _canvas_cb is None: ... (unchanged)
    result = _canvas_cb(session_key, slug, html)   # existing call, unchanged
    if not isinstance(result, ToolResult): ...    # unchanged
    # NEW: persist only on success, and never fail the tool over storage.
    if result.success and project_path:
        try:
            from utils.canvas_store import save_canvas
            meta = save_canvas(project_path, slug, html)
            if meta is not None:
                result.output += f" (saved to {meta['path']})"
        except Exception:  # noqa: BLE001 — storage is best-effort
            _logger.exception("canvas persist failed for %s", slug)
    return result
```

Notes: persistence AFTER the tab opens (a failed open must not leave a
file the user never saw). No `project_path` (tool invoked outside a
project surface) → tab-only, exactly today's behavior. Storage failure
never flips a successful open to an error.

### 2.3 `ui/window.py` — `_canvas` (:1392) + lifecycle wiring

`_canvas` body is **unchanged** (open/focus/degrade semantics stay). Two
additions:

1. **Persisted canvases refresh (audit BUG #4 — placement NORMATIVE).**
   After a successful open, refresh the Canvases tab list if a project is
   open. The refresh call goes in `_ui`'s `finally` block **after**
   `done.set()`, wrapped in its own `try/except Exception` + log — NEVER
   inside the open `try` (whose except sets `box["error"]` and would flip
   a successful open to a tool failure, skipping persist). In the
   main-thread inline path (item 3 below) the same finally-refresh runs
   inline after the body. A refresh failure only logs; it changes no
   result.

2. **Tab wiring** (in `_wire_feed`, next to FeedTab creation :619 and
   `set_feed_tab` :622):

```python
from ui.views.canvases_tab import CanvasesTab
self._canvases_tab = CanvasesTab()
self._left_panel.set_canvases_tab(self._canvases_tab)
```

   And in the composed project-opened lambda (:694) append, **last**
   (precedent: `seed_project_prompts` comment — a failure here must never
   skip lifecycle cleanup above):

```python
self._canvases_tab.on_project_opened(n, p),
```

   In the composed closed lambda (:724) append last:

```python
self._canvases_tab.on_project_closed(name),   # clears list, drops project
```

   The `_canvas` closure also needs the tab handle for refresh — it is a
   nested def inside the same wiring method; capture
   `canvases_tab = self._canvases_tab` before defining `_canvas`, or
   reference `self._canvases_tab` (attribute lookup at call time — the
   closure already uses `self._main_content`). Use the attribute; simpler
   and matches the existing style.

3. **Open/delete actions** (window owns them; the tab is view-only):

```python
def _on_canvas_open(self, project_path: str, slug: str) -> None:
    """Card click → replay through the EXISTING _canvas path."""
    from utils.canvas_store import read_canvas
    html = read_canvas(project_path, slug)
    if html is None:
        self._on_command_text("", f"canvas: could not read {slug}")
        return
    self._canvas_open_html(slug, html)   # see note below

def _on_canvas_delete(self, project_path: str, slug: str) -> None:
    from utils.canvas_store import delete_canvas
    if delete_canvas(project_path, slug):
        self._canvases_tab.refresh()
    else:
        self._on_command_text("", f"canvas: could not delete {slug}")
```

   **Refactor note (required) — audit BUG #1 CRITICAL, main-thread inline
   path NORMATIVE:** `_canvas` is currently a nested closure inside the
   wiring method. Extract its UI body into a window method
   `_canvas_open_html(self, slug, html) -> ToolResult` and have the
   closure call it. **The card-click path runs ON THE MAIN THREAD**
   (GTK `script-message-received` signal), where the tool path's
   `GLib.idle_add(_ui)` + `done.wait(2.0)` **deadlocks for 2 s and always
   fails** (executed proof: idle callback queued from a blocked main
   thread never runs). Pin BOTH branches in `_canvas_open_html`:

```python
def _canvas_open_html(self, slug, html):
    if threading.current_thread() is threading.main_thread():
        return self._canvas_ui_body(slug, html)   # inline, no hop, no wait
    # off-main-thread (tool) callers: existing idle_add + wait(2.0) hop
    ...
```

   (`GLib.MainContext.default().is_owner()` is an acceptable equivalent;
   the module-level `main_context_is_owner` does not exist on this GLib
   build — executed.) The refresh tail (item 1) runs after the body in
   BOTH branches. No behavior change to the tool path. `_on_canvas_open`
   calls the method directly. Extraction must pass NO `session_key` to
   `append_live` (SPEC-71 refusal preserved — audit vector J).

4. **Click routing (audit BUG #7 — epoch pin REQUIRED):** `CanvasesTab`'s
   surface posts `{action, slug}` via its own script handler
   (`"canvases"`). The tab forwards to injected callbacks
   `set_on_canvas_action(cb)` where `cb(action, slug)`; window installs a
   handler that resolves the **current** project path via
   `self._project_handler.get_active_project_path()` at click time (never
   trusts a path baked into the page), then dispatches open/delete.
   Unknown actions ignored (feed precedent). **Stale-card race (BUG #7):**
   `load_html` is asynchronous — after close/switch the old document
   stays painted and clickable until the new load finishes, so
   click-time resolution alone can open the *new* project's same-slug
   canvas from a stale card. Pin an epoch counter (matches
   `FeedSurface`'s own epoch pattern): `CanvasesTab` bumps `_epoch` on
   every `on_project_opened`/`on_project_closed`/`refresh`;
   `set_canvases(metas, epoch)` captures it into the surface, and the
   surface stamps the epoch into posted messages
   (`{action, slug, epoch}`); the tab drops any message whose epoch ≠
   current before forwarding. (Pointer-disable during load is an
   acceptable alternative; epoch is the pinned choice.)

### 2.4 `render/canvases_html.py` (NEW, ~220 lines)

Pure renderer, modeled on `render/feed_html.py` (escape everything, no
sanitizer — card fields are our own metadata, never raw canvas HTML):

```python
CANVASES_CSS = """..."""          # modern card grid, see design notes
CANVASES_SCRIPT = """..."""       # delegated click → postMessage
CANVAS_CARD_LIMIT = 2000          # same number as feed body limit

def render_canvas_card(meta: dict, *, revealed: bool = False) -> str:
    """One summary card. meta keys from canvas_store.list_canvases:
    slug, path (rel), bytes, mtime_ns. Fields rendered (all escaped):
      - title: meta["title"] from list_canvases (extracted <title>, capped
        200 chars; fallback slug-title) — audit BUG #8 (PM at-a-glance
        purpose). Author/session are NOT recorded anywhere (no sidecar in
        v1) — the card does not show them; stated here, not implied.
      - slug chip, human size, modified time formatted as local
        `YYYY-MM-DD HH:MM` (pinned; audit BUG #8)
      - Open + Delete buttons (data-canvas-action / data-canvas-slug)
    No body text — the canvas HTML itself is NEVER inlined into a card."""

def render_canvases_document(metas: list[dict]) -> str:
    """Full document, newest first (input order preserved). Empty →
    <div class="canvas-empty">No canvases yet…</div> + CANVASES_SCRIPT."""
```

**Design (PM: “modern, contemporary”):** a responsive card grid
(`grid-template-columns: repeat(auto-fill, minmax(180px, 1fr))`), dark
glass cards (`#1f2335` ground matching feed `#1a1b26` page), 14px radius,
1px `#3b4261` border, soft shadow, hover lift (translateY −2px, brighter
border/shadow), gradient top hairline, a slug-derived hue chip (hash of
slug → one of the feed accent palette), monospace slug, muted meta row,
accent “Open” button + ghost “Delete”. Entrance animation reuses the
feed card's 0.35s opacity keyframes concept (define locally; do not
import feed CSS).

`CANVASES_SCRIPT`: delegated document click on
`button[data-canvas-action]`, posts
`{action: btn.getAttribute("data-canvas-action"), slug: btn.getAttribute("data-canvas-slug")}`
to `window.webkit.messageHandlers.canvases`. Mirrors `FEED_SCRIPT`
exactly (no body reads, no DOM writes beyond this).

### 2.5 `ui/views/canvases_surface.py` (NEW, ~200 lines) + `ui/views/canvases_tab.py` (NEW, ~120 lines)

`CanvasesSurface` — a trimmed clone of `FeedSurface`'s mechanism
(`create_feed_surface` cannot be reused: it hardcodes handler name
`"feed"`, `render_feed_card`, epoch/patch machinery, and `set_cards`
taking `FeedCardData`). Reuse means copy the **document lifecycle**, not
the class:

- `__init__(self, on_action)`: WebKit settings JS **off**; register
  `"canvases"` script handler; connect `script-message-received::canvases`;
  `LiveGuard().compile(...)` → enable JS only on successful attach
  (fail-closed, identical comments/semantics to feed_surface:282-340).
- `set_canvases(metas: list[dict])`: epoch++, render via
  `render_canvases_document`, `load_html` (full reload every time — the
  list is small; no patch machinery. This is the deliberate simplification
  vs FeedSurface and must be stated in the module header.)
- `_on_script_message(manager, value)`: `to_json(0)` → `json.loads`;
  non-dict drop; require `action`/`slug` both `str`; call
  `self._on_action(action, slug)` in try/except (log, never raise into
  WebKit). `scroll_state` handling: the canvases document has no scroll
  script — ignore unknown actions at the tab level; the surface needs no
  scroll protocol (host ScrolledWindow owns scrolling; see FeedTab's
  `PolicyType.NEVER` vertical + webview fills viewport — copy that).
- `webview` property; `_on_load_failed`/`_on_web_process_terminated`:
  log + clear in-flight flag only (no recovery machinery — next
  `set_canvases` reloads; state this simplification in the header).
  **Stated consequence (audit BUG #11):** without `FeedSurface`'s
  epoch/`_load_in_flight` guard, rapid refreshes queue multiple
  `load_html`s — WebKit applies them in order so last-wins holds, but a
  `load-failed` on an earlier queued load can clear state a later load
  needs. Cosmetic only (next refresh repaints); header comment must say so.
- `create_canvases_surface(on_action) -> CanvasesSurface | None`: returns
  None when WebKit unavailable (same `NO_WEBKIT` env gate shape as
  feed_surface:34-41). **Must also replicate the registration-failure
  shape (audit BUG #11):** `register_script_message_handler("canvases")`
  returning False inside `__init__` raises RuntimeError, caught by the
  factory → None (mirrors feed_surface:299-300), so a refused handler can
  never yield a silently click-dead surface.

`CanvasesTab(Gtk.Box)` — view container mirroring `FeedTab`'s host half
*without* its toolbar:

- `__init__`: vertical Box; `Gtk.ScrolledWindow` (`.canvases-scroll`,
  vertical `PolicyType.NEVER`, hexpand/vexpand) as sole child initially
  holding a placeholder label (“Open a project to see canvases” is NOT
  shown — the tab page exists only inside the open-project notebook, so
  the placeholder is only for the pre-attach instant; use an empty label).
- `attach_html_surface(on_action)`: idempotent (returns existing surface);
  `create_canvases_surface(on_action)`; None → `_show_no_webkit()` label
  “Canvases require WebKit (unset NO_WEBKIT)” (feed precedent, css class
  `canvases-no-webkit`).
- `set_canvases(metas)`: forwards to surface; no surface → no-op.
- `set_on_canvas_action(cb)`: stores callback; `attach_html_surface`
  wires surface's `on_action` to `lambda action, slug: cb(action, slug)`
  guarded try/except at the surface (already) — the tab adds no logic.
- `on_project_opened(name, path)`: stores `project_path`; `refresh()`.
- `on_project_closed(name)`: clears `project_path`; `set_canvases([])`.
- `refresh()`: `from utils.canvas_store import list_canvases`;
  `self.set_canvases(list_canvases(self._project_path))` when a project
  is set, else `set_canvases([])`. Import at call time (feed_tab imports
  feed_surface lazily the same way) to keep module import light.
- `show_empty_state()`: `set_canvases([])` (empty document renders the
  “No canvases yet” state from the renderer).

### 2.6 `ui/views/left_panel.py` — third nested page

- `__init__` state next to `_feed_tab` (:126):

```python
self._canvases_tab = None  # type: CanvasesTab | None (TYPE_CHECKING import)
```

- Setter/getter mirroring `set_feed_tab` (:459):

```python
def set_canvases_tab(self, canvases_tab) -> None:
    """Store CanvasesTab reference. Called by window before any project opens."""
    self._canvases_tab = canvases_tab

def get_canvases_tab(self):
    return self._canvases_tab
```

- `open_project_view(feed_tab)` (:467): add a third parameter
  `canvases_tab` as `open_project_view(self, feed_tab, canvases_tab)`.
  Audit census (BUG #5b): exactly ONE production caller (window.py:697),
  ZERO test callers — the signature change is safe; no default, no test
  fakes to update (any future caller fails loudly, which is correct). Page order: **0 File Tree,
  1 Feed, 2 Canvases**. Canvases page wrapped in a `Gtk.Box` like Feed
  (`feed_box` precedent — a Notebook page child must be parentable;
  CanvasesTab is a Box so it could be appended directly, but wrap for
  symmetry and to keep `close_project_view`'s unparent logic uniform).
  Append after the Feed page:

```python
canvases_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
canvases_box.set_vexpand(True)
canvases_box.append(canvases_tab)
nested_nb.append_page(canvases_box, Gtk.Label(label="Canvases"))
```

- `close_project_view()` (:514): before the reverse `remove_page` loop,
  unparent the tab from its box (mirror the Feed unparent at :537-539):

```python
canvases_page = nested_nb.get_nth_page(2)
if canvases_page is not None and self._canvases_tab is not None:
    canvases_page.remove(self._canvases_tab)
```

  The existing loop removes all pages in reverse order regardless —
  keep it (it already handles page 2). Update the stale comment
  “Page 1 = Feed tab, Page 0 = File Tree tab”.

- `switch_to_file_tree_tab()` (:562) unchanged (page 0).

### **`ui/window.py` caller update**

`open_project_view(self._feed_tab)` (:697) becomes
`open_project_view(self._feed_tab, self._canvases_tab)`.

### Files NOT changed (already correct)

- `agent/tools.py` — **NOT CHANGED.** Verified (audit vector H):
  `execute_tool` injects `args["project_path"]` at `agent/tools.py:3266`
  before dispatch; the canvas lambda forwards `**kwargs`. No permitted
  exception remains.
- `ui/views/chat_surface.py` — `append_live` signature already supports
  the replay path (`fullbleed=True`, session_key default refuses
  reporting — canvas stays refusal-only, unchanged).
- `ui/views/main_content.py` — `create_chat_tab` focus-if-exists +
  `surface_for_mount` already do everything `_canvas` needs.
- `render/feed_html.py`, `ui/views/feed_surface.py`, `ui/views/feed_tab.py`
  — copied patterns, no edits.
- `utils/feed_store.py` — only **imported** (`_ensure_gitignore_entry`),
  not modified.
- `docs/specs/SPEC-GROUP-AGENT-TOOLS.md` — its “Out” row is superseded by
  this spec; add a one-line pointer in §8 follow-up instead of editing
  history (see §8 below).

---

## 3. Data Flow

```
agent calls canvas(name="Chess", html=...)
  → group_tools.canvas: slugify → "chess", size check ≤512KiB
  → window._canvas(_session_key, "chess", html)  [thread hop, idle_add]
      → create_chat_tab("canvas:chess") focus-or-create
      → surface.clear(); live? append_live(html, fullbleed=True)
                         : sanitize_agent_html + static append (degraded)
      → ToolResult(success, "opened canvas chess")
  → group_tools: result.success && project_path
      → canvas_store.save_canvas(project_path, "chess", html)
          → <project>/.crabcakes/canvases/chess.html (atomic, fsync)
          → gitignore entry ".crabcakes/canvases/" (once)
      → output += " (saved to .crabcakes/canvases/chess.html)"
  → window _ui tail: canvases_tab.refresh()   [main thread]

project opens (window.py:694 lambda, appended LAST):
  → left_panel.open_project_view(feed_tab, canvases_tab)   [3 pages]
  → canvases_tab.on_project_opened(name, path)
      → refresh(): list_canvases(path) → surface.set_canvases(metas)
          → render_canvases_document → load_html

user clicks Open on a card:
  → CANVASES_SCRIPT postMessage({action:"open", slug})
  → CanvasesSurface._on_script_message → on_action("open", slug)
  → CanvasesTab cb → window handler:
      path = project_handler.get_active_project_path()   # click-time
      html = canvas_store.read_canvas(path, slug)        # ≤512KiB recheck
      None → _on_command_text error bubble
      else → _canvas_open_html(slug, html)  [same body as tool path]

user clicks Delete:
  → same route, action="delete"
  → canvas_store.delete_canvas(path, slug) → True → tab.refresh()
  → an OPEN canvas tab for that slug is left alone (documented: deleting
    the file does not close the live tab; next canvas() call re-saves)

project closes (window.py:724 lambda, appended LAST):
  → canvases_tab.on_project_closed(name) → set_canvases([]), path=None
  → left_panel.close_project_view() unparents tab, removes pages reversed
```

---

## 4. File Change Summary

| File | Change | ~Lines | Risk |
|---|---|---|---|
| `utils/canvas_store.py` | NEW pure store | +180 | med (symlink/atomic paths) |
| `render/canvases_html.py` | NEW pure renderer + CSS + script | +220 | low |
| `ui/views/canvases_surface.py` | NEW WebKit surface (FeedSurface clone, trimmed) | +200 | med (handler registration, LiveGuard) |
| `ui/views/canvases_tab.py` | NEW container view | +120 | low |
| `agent/group_tools.py` | `canvas()` persist-on-success | +12 | low |
| `ui/views/left_panel.py` | canvases_tab state/setter, 3rd page, close unparent, signature | +30/−3 | med (notebook page indices) |
| `ui/window.py` | extract `_canvas_open_html`, refresh hook, tab construct+wire, open/delete handlers, lambda appends | +80/−10 | med (thread hops, lifecycle order) |
| `docs/ARCHITECTURE.md` | §3.21z* entry | +25 | none |
| tests (below) | store, renderer, tab routing, panel pages, persist-on-success | +450 | — |

---

## 5. Implementation Order

1. `utils/canvas_store.py` + `tests/test_canvas_store.py` — pure, no GTK;
   run green before touching UI.
2. `render/canvases_html.py` + `tests/test_canvases_html.py` — pure
   string assertions (escaping, empty state, script shape).
3. `agent/group_tools.py` persist hook + test (canvas tests live in
   `tests/test_canvas_tab_guard.py` — audit BUG #9; there is no
   `tests/test_group_tools.py`. Add the persist cases there or in
   `tests/test_canvas_store.py`'s group-tools section, fake `_canvas_cb`,
   tmp project).
4. `ui/views/canvases_surface.py` + `ui/views/canvases_tab.py` + xvfb
   tests (attach, set_canvases renders, script message → callback, NO_WEBKIT).
5. `ui/views/left_panel.py` third page + `close_project_view` unparent +
   update panel tests (page count/order, close leaves tab reusable).
6. `ui/window.py`: extract `_canvas_open_html` (behavior-preserving),
   construct+wire tab, lifecycle appends, open/delete handlers; existing
   canvas tests green unchanged.
7. Docs (§8). Full-suite run.

---

## 6. Acceptance Criteria

- [ ] `canvas(name, html)` with a project open **and** a successful tab
  open writes `<project>/.crabcakes/canvases/<slug>.html` byte-identical,
  and the tool output gains ` (saved to .crabcakes/canvases/<slug>.html)`.
- [ ] Failed tab open (surface destroyed / timeout / unwired) writes **no**
  file. Storage failure never fails a successful open.
- [ ] No project (`project_path` empty) → tab-only behavior, no file, no error.
- [ ] Slug/size edge cases keep today's behavior (empty → `canvas name is
  empty`; >512 KiB → exceeds; names >40 chars **truncate** silently via
  slugify — audit BUG #5a, the `len>40` error branch is unreachable today)
  and write nothing on error.
- [ ] Card Open from the main thread does NOT deadlock: `_canvas_open_html`
  runs its UI body inline when called on the main thread (audit BUG #1,
  CRITICAL). Two concurrent same-slug saves never share a tmp path
  (BUG #2). `save_canvas(None/"", …)` returns None without raising (BUG #3).
- [ ] Symlinked `.crabcakes/canvases/` escaping the project, or symlinked
  target file: save/read/delete refuse (`None`/`None`/`False`), nothing
  written outside.
- [ ] Projects notebook shows pages in order **File Tree, Feed, Canvases**
  when a project is open; closing removes all three and the panel can
  reopen on the next project (existing idempotency guards intact).
- [ ] Canvases tab lists exactly the project's stored canvases (newest
  first); switching projects swaps the list; closing clears it.
- [ ] Card Open replays stored HTML through the existing canvas path:
  live when JS enabled, sanitized-static + `(scripts off)` when not —
  identical to a fresh `canvas()` call with the same HTML.
- [ ] Card Delete removes the file and the card; deleting twice is a
  no-op success; deleting does not close an already-open tab.
- [ ] `report_interaction` from a canvas tab still refuses (no session
  stamped) — SPEC-71 behavior unchanged.
- [ ] `.gitignore` gains `.crabcakes/canvases/` (helper called on every
  successful save; whole-line idempotent — duplicate-line race accepted
  per feed precedent, audit BUG #6) and a gitignore write failure never
  fails a landed save (BUG #3).
- [ ] Full test suite: no new failures vs the known baseline **re-pinned
  at implementation time** (audit BUG #9 — do not carry the SPEC-71-era
  baseline claim unverified; schema-budget trio + GTK skips were the
  last verified baseline).

**Acceptance rows** R-72-1..7 as drafted (audit verified no `R-72-*` ids
exist in `docs/acceptance/rows.yaml` — max is `R-22`/`R-66S`; no collision,
no renumbering needed): R-72-1 persist-on-success, R-72-2 no-write-on-failure,
R-72-3 symlink refusal, R-72-4 tab page order + close/reopen, R-72-5
open replays via `_canvas_open_html` (incl. main-thread inline path),
R-72-6 delete idempotent, R-72-7 read re-checks 512 KiB cap.

---

## 7. Edge Cases

| Case | Expected behavior |
|---|---|
| `.crabcakes` is a regular file | `_ensure_crabcakes_dir` raises RuntimeError in other stores; canvas_store catches OSError/RuntimeError → save returns None, tab still opens, output has no saved suffix |
| `canvases/` dir pre-created as symlink to outside | realpath containment refuses (None/[]/False); tab opens, nothing persisted |
| Two agents save same slug concurrently | unique pid+tid tmp names (BUG #2 pin); atomic replace, last-wins; no torn files, no FileNotFoundError loser |
| Canvas HTML > 512 KiB hand-placed on disk | `read_canvas` returns None (cap re-checked); card still lists it (size shown); Open errors visibly instead of slicing a script |
| Slug is a name that slugifies to another canvas's slug (`Chess!` vs `Chess?`) | same file, last-wins (today's tab behavior — focus-or-create — matches) |
| Project with no canvases dir | tab shows renderer empty state; no dir created by listing |
| WebKit unavailable (`NO_WEBKIT`) | tab shows “Canvases require WebKit (unset NO_WEBKIT)”; storage/persistence unaffected |
| LiveGuard compile fails | JS off (fail-closed); cards render static, Open still works (degraded path) |
| Click after project switch but before refresh lands | epoch guard (BUG #7 pin): surface stamps epoch into the message; tab drops mismatches — a stale card cannot open the new project's same-slug canvas. Click-time path resolution (current project) still applies to in-epoch clicks |
| Card Open clicked (main thread) | `_canvas_open_html` inline path (BUG #1 pin) — no idle hop, no wait; tool-thread path unchanged |
| `save_canvas(None or "", …)` / unwritable `.gitignore` | returns None (guard-order pin) / save still lands (gitignore in own try) — never raises (BUG #3) |
| Canvas file with `<title>` in head | card shows extracted title (≤200 chars, escaped); no `<title>` → slug-title fallback (BUG #8) |
| Delete while the canvas tab is open | file + card gone; open tab untouched (documented above) |
| Very many canvases (hundreds) | full reload per `set_canvases` is O(n) HTML; acceptable for this feature; no pagination in v1 |

---

## 8. ARCHITECTURE.md Updates Required

- New `### 3.21z*` subsection (next free letter at implementation time):
  canvas persistence (store path, atomic write, symlink refusal,
  gitignore), persist-on-success-only rule, Canvases tab triple
  (renderer/surface/tab), page order in the Projects notebook, and the
  explicit non-goals (no auto-reopen on startup, no session stamping —
  `report_interaction` still refuses on canvas).
- One-line pointer in `docs/specs/SPEC-GROUP-AGENT-TOOLS.md` §1 Out table
  (“Saving canvas HTML to disk — superseded by SPEC-72”) — a status note,
  not a rewrite of the shipped spec.
- `knowledge/` — no change (canvas tool docs already describe open/focus;
  persistence is internal). Flag if the auditor disagrees.

---

## Self-audit (steelFramedSpecWriter Rule 9)

1. Every code sample traced? Signatures verified by `inspect` above
   (`slugify`, `create_feed_surface`, `append_live`, `create_chat_tab`,
   `get_active_project_path`, `open_project_view`/`close_project_view`,
   `attach_html_surface`). `group_tools.canvas` body read verbatim.
2. Exceptions: store functions enumerate OSError paths and return failure
   values; `_ensure_crabcakes_dir` RuntimeError is caught by the store's
   broad `except (OSError, RuntimeError)` in save (specify at
   implementation: wrap makedirs in the same try as the write).
3. Key structures: slug is the filename stem; `canvas:<slug>` is the tab
   key; no new composite keys invented.
4. Data flow traced end-to-end in §3 against actual call sites
   (group_tools → window closure → MainContent → surface; window lambda
   composition :694/:724; FeedLoadMixin open path).
5. Open risk for the auditor (v1) → RESOLVED in v2 by pre-flight audit
   `.crabcakes/debugger_audit_spec72.md`: (a) private gitignore import —
   acceptable, no cycle (audit verified); (b) signature change — census
   shows one caller, zero test callers (audit BUG #5b); (c) thread-hop
   extraction — audit found the CRITICAL main-thread deadlock (BUG #1);
   v2 pins the inline fast path. Remaining pins for the re-audit: unique
   tmp names (BUG #2), guard order + gitignore try (BUG #3), refresh in
   finally after done.set() (BUG #4), epoch click guard (BUG #7), title
   extraction + mtime format (BUG #8).
