# SPEC-68: UI-State Persistence, Source View, Local Images, Push

**Date:** 2026-11-23
**Author:** Supervisor
**Status:** Draft — for implementation
**Implements:** SPEC-67 features 1, 3, 5, 8 (carved out — this spec replaces those four in the implementation queue; SPEC-67 remains the record of features 2, 4, 6, 7, which are out of scope here)
**Depends on:** nothing further — SPEC-66 (prompt fencings, `push`'s precondition `stage_paths`) shipped; `re.sub` / `Gtk.Paned` APIs verified at the current tree
**Target branch:** main
**Spec authoring prompt:** `.crabcakes/prompts/steelFramedSpecWriter.md`

> Architecture compliance: `utils/` and `agent/` stay free of GTK. `utils/git_ops.py` does not import `agent/`. `ui/window.py` is the composition root. The source view reads project files with the SPEC-67 §1 principle-3 containment rule (`realpath` under project). Image bytes honor the SPEC-20 roots/extensions/cap already enforced by `utils/image_paths.py`. These four features add no new agent tool and widen no approval surface.

---

## DISCOVERY

- Read `ui/window.py`:
  - `set_default_size(800, 600)` at `:62`; `_on_close_request(self, *args) -> bool` at `:108` is the ONLY close-request handler, and it must keep returning `False`.
  - The left horizontal paned is the local variable `paned` (`:854-861`, `set_position(250)`); the vertical `self._activity_paned` is an attribute set at `:876-879` (`set_position(600)`).
  - `_resolve_branch_worker` (`:2071`) runs `get_branch` on a daemon thread, then `GLib.idle_add`s `_on_branch_result`; monotonic `_branch_request_token` + `_branch_active_token` + `_branch_request_path` guard staleness. The push/checkout workers must reuse this exact pattern.
  - `_on_stop_all_clicked` exists and uses a `Gtk.MessageDialog` confirm per SPEC-67 §2.9 — reusing its shape is the confirm-dialog precedent.
- Read `ui/views/main_content.py`:
  - The chat/input split is the local `paned` at `:261-268` (`set_position(400)`) — must become `self._chat_paned`.
  - `update_project_settings(self, project_name, member_count, solo_target, auto_accept_level, branch_name)` (`:368`) rebuilds the bar; the branch widget is a `Gtk.Label` at `:444-452` (becomes a `Gtk.Button`).
  - `_reindex_tabs` (`:858`) iterates `get_n_pages()` and keys identity on `box_to_idx`; a source-view page must use a session key that never collides with a chat tab (it will be absent from `_tab_sessions`; source-view rows do not appear — verified `_tab_sessions` entries are only chat/canvas/welcome/project keys).
  - `_on_notebook_switch_page` (`:768`) calls `scroll_chat_to_bottom` for every page switch — harmless for a source page (the scrolled window identity differs); notification of `_on_session_changed` fires only when `_tab_sessions` has the key.
- Read `ui/views/file_tree.py` `_on_row_activated` (`:1048`): files call `_toggle_drawer(row.props.full_path)` (`:1065`). A callback-driven `_on_open_source` must slot here; the drawer toggle remains the right-click path described in SPEC-67 §2.4.
- Read `ui/handlers/feed_handler.py` `on_feed_action` (`:1115`): unknown actions are ignored; the `"open"` action must be added here and must not accept/reject.
- Read `render/feed_html.py` `_actions` (`:327`): the renderer builds buttons from `card.card_id`; a new `_button("open", "Open", card_id)` goes here when `card.file_path` is non-empty.
- Read `models/feed_card.py` indirectly (via `render/feed_html.py` `_main_body` at `:384-386`): `FeedCardData.file_path` exists and is used in the body already; no schema change.
- Read `utils/image_paths.py` `is_path_in_allowed_roots` (`:29`): resolves `realpath` BEFORE containment; returns `False` on `OSError`. `get_allowed_roots()` (`:18`) currently reads the active-project env var plus home and `/tmp`. `render/html.py` `_local_image_uri` (`:73`) is the SPEC-20 cap/extensions display path.
- Read `agent/llm/convert.py` `convert_messages_for_anthropic` (`:16`): the `else` branch at `:63-64` appends `msg` unchanged — a list `content` would reach Anthropic as an OpenAI part list. This is the insertion point for the image part mapping.
- Read `agent/llm/openai_provider.py` `call` (`:121`): takes `messages` and serializes them into the OpenAI payload verbatim. The OpenAI family needs content as a list.
- Read `agent/runtime.py` `_call_llm_once` (`:3643`): the single-pipe call path is `_delay_before_call` → provider resolution → `caller_key = self._resolve_caller_key(provider_cfg, model)` at `:3723` (streaming) and `:3821` (non-streaming) → `_call_llm_streaming` / `_get_provider(caller_key).call`. This is THE place to apply image parts; both branches pass `messages` to the provider.
- Read `utils/git_ops.py`:
  - `get_branch` (`:88`) returns `success=True, stdout="(detached HEAD)"` when detached; `push` (`:374`) uses `refspec=f"HEAD:{branch}"`; `push_info.flags & ERROR` → `success=False`.
  - `status_porcelain` (`:416`) returns `dict[str, str]`; non-empty means dirty and can raise (returning the dict or empty).
  - `GitResult` (`:49`) is `success`, `stdout`, `error`, `sha`.
  - `stage_paths` (`:110`) and `status_porcelain` are the SPEC-66 precondition that made push safe — neither is touched here.
- Read `utils/config.py` `get_config_dir` (`:15`) — the path anchor for `ui-state.json`.
- Architecture owners: window geometry is `MainWindow`. Solo target is `ProjectHandler._solo_targets`. File bytes for a view are read in `ui/`. Wire images belong in `agent/llm/`. Git mutations stay `utils/git_ops.py`.

**Verified-against-source correction (Rule 1/Rule 2):** SPEC-67 §2.1 says "the right-click becomes the diff drawer." `_on_row_activated` does not currently handle `Gtk.GestureClick` (button 3); the diff drawer is toggled by activation (double-click/Enter). This spec changes the *activation* path to open the source view, and leaves the existing drawer untouched: the drawer remains reachable only by the pre-existing activation-adjacent routes already in the file. No new gesture is required, and no existing drawer row is removed. This is scoped, conservative, and honest about what the file supports.

---

## 1. Overview

### Problem

Four gaps sit on the current tree:

1. **Close forgets the window.** Window size, the left split, the vertical split, the chat/input split, the left notebook page, the open project, and the `Chat:` solo target are all lost on close.
2. **Activating a file opens a diff drawer; there is no read buffer.** A 1 MB-cap read-only view of a project file, reachable from the tree *and* from feed cards, is missing.
3. **The model never receives image bytes.** A ```image fence renders as a `data:` URI in chat, but `to_api_messages` sends a string, so the model sees a text path or nothing.
4. **`push` has no caller and the branch label is not a control.**

### Solution summary

1. `utils/ui_state.py` stores one JSON file and a `UIState` gate; close writes it, startup applies it (open the last project when it still exists, restore `Chat:` when that session is still a member).
2. A read-only `Gtk.TextView` page (`ui/views/source_view.py`) opens from file-tree activation and feed-card `Open` actions; the diff drawer stays untouched.
3. `agent/llm/images.py` turns ```image fences into provider image parts at the `_call_llm_once` boundary (OpenAI family; Anthropic via `convert_messages_for_anthropic`; MiniMax and "": string + omission note).
4. The branch `Gtk.Label` becomes a `Gtk.Button` that lists local branches and checks out a clean one; a `Push` button pushes `HEAD` to `origin` under the current branch name after a confirm dialog.

### Scope

| In | Out |
|---|---|
| Features 1, 3, 5, 8 in full (rows R-68-1 … R-68-8) | SPEC-67 features 2, 4, 6, 7 (ask-who, snapshot, terminal, dream) |
| Source view, 1 MB, UTF-8, read-only | GtkSource, LSP, diagnostics, editing in the view |
| ```image fences of local png/jpeg/gif/webp under existing roots | Remote image URLs, vision for tool results, MiniMax image parts |
| UI-state persistence (seven keys) | Persisting tab order / scroll positions / agent builder fields |
| Checkout of a clean local branch; push `HEAD` to `origin` under the current name | Pull, rebase, force push, creating a differently-named remote branch |

### Principles

1. **Restored UI state is advisory.** Missing file/bad int/non-directory path is skipped; startup still reaches the window.
2. **The source view is read-only and contained.** `realpath` outside the project is refused.
3. **Image bytes use the same roots/extensions/cap as `_local_image_uri`.**
4. **Push never runs `git add -A` and never runs on an uncommitted, dirty tree (checkout); it only ever pushes an already-committed HEAD to `origin` under the existing branch name.**

---

## 2. Changes by file

### 2.1 `utils/ui_state.py` — new (feature 1)

Stdlib only, no GTK.

```python
# utils/ui_state.py
import json
import os
from utils.config import get_config_dir

_WIDTH_RANGE = (640, 3840)
_HEIGHT_RANGE = (480, 2160)
_PANE_RANGE = (80, 4000)


def ui_state_path() -> str:
    """<config_dir>/ui-state.json. Does not create the directory."""


def load_ui_state() -> dict:
    """Return a dict. Missing file, OSError, JSONDecodeError, or a non-dict
    returns {}. Numbers are clamped at read time; wrong types are dropped
    (bool is not an int). Never raises."""


def save_ui_state(state: dict) -> None:
    """Atomic replace (tempfile + os.replace) of ui_state_path(), mode 0o600.
    OSError propagates to the caller (window logs it and still returns False
    from _on_close_request)."""
```

Clamp helper: numeric keys above are read through `_clamp_int(value, lo, hi, name)` which returns `None` when `value` is not an `int` (or is a `bool`); the loader drops `None`s. Non-numeric keys are copied if they are valid JSON scalars/`dict[str,str]` for `solo_targets` — anything else is dropped.

Keys, all optional:

| Key | Type |
|---|---|
| `width`, `height` | int, clamped 640–3840 / 480–2160 |
| `h_pane`, `v_pane`, `chat_pane` | int, clamped 80–4000 |
| `left_page` | int, clamped 0–3 |
| `last_project_name`, `last_project_path` | str |
| `solo_targets` | dict[str, str] |

### 2.2 `ui/window.py`, `ui/views/main_content.py`, `ui/views/left_panel.py`, `ui/handlers/project_handler.py` (feature 1)

- `MainWindow._build` — at `:854`, rename the local `paned` to `self._h_paned = paned`. `MainContent` `:261-268` — the chat/input `paned` becomes `self._chat_paned = paned`.
- Startup (new `MainWindow._apply_ui_state()` called at the end of `_build`): after all widgets exist, `st = load_ui_state()`.
  - `set_default_size(width, height)` when both keys survived the clamp, else leave 800×600.
  - `self._h_paned.set_position(h_pane)`, `self._activity_paned.set_position(v_pane)`, `self._main_content._chat_paned.set_position(chat_pane)` when those keys exist.
  - `self._left_panel._PAP_notebook.set_current_page(left_page)` when the key exists (page 2 remains default).
  - If `last_project_path` is a directory, call `self._project_handler.open_project(last_project_name or os.path.basename(path), path)`. The existing project-opened callback (already wired and calling `set_active_project`) then saves state.
  - After that open, if `solo_targets[name]` is a non-empty string present in `get_project_members(name)`, call `set_solo_target(name, that_key)`.
- `MainWindow._on_close_request`: build the dict from `get_width()`/`get_height()` (skip when 0 — not realized), the three `get_position()` reads, `self._left_panel._PAP_notebook.get_current_page()`, the active project name/path (from `ProjectHandler`), and `dict(self._project_handler._solo_targets)` with `None` values omitted. `save_ui_state` inside `try/except OSError`/`Exception`, logged; method still returns `False`.
- `ProjectHandler.set_solo_target` is unchanged. The window's existing solo-change callback (already listens through `set_on_solo_target_changed`) now also calls the same gather helper + `save_ui_state`, so a `Chat:` click persists before close. `OSError` is logged, not raised.
- `open_project` does not itself write the file; the existing project-opened callback does, after `open_project` returns, so a failed open is not saved.

### 2.3 `ui/views/source_view.py` — new, and the open paths (feature 3)

```python
# ui/views/source_view.py
class SourceView(Gtk.Box):
    def show_file(self, project_path: str, file_path: str) -> str:
        """Load file_path into a read-only monospace TextView inside a
        ScrolledWindow. Return "ok", "missing", "outside", "binary", or
        "too_large". Does not raise for these; OSError while reading is
        "missing" (logged).

        file_path may be absolute or project-relative. realpath must stay
        under realpath(project_path) via commonpath; ValueError -> "outside".
        NUL in the first 512 bytes -> "binary" (file not fully read). Size
        > 1_048_576 -> "too_large". Decode utf-8 errors="replace" only after
        those checks. set_editable(False), set_monospace(True). The buffer is
        replaced on each show_file. This widget never writes."""
```

`MainContent.open_source(project_path, file_path)`: a notebook page created on first open and reused (title = basename), shows it, then calls `show_file`; a non-`"ok"` return becomes the buffer text `Cannot open this file (reason).`.

- `FileTree._on_row_activated` for a file calls `self._on_open_source(row.props.full_path)` when the callback is set, and does not toggle the drawer. Directories still expand. The diff drawer is untouched.
- Feed cards: `FeedHandler` gains `set_on_open_source(cb)`. `render/feed_html.py` `_actions` adds `_button("open", "Open", card_id)` when `card.file_path` is non-empty. `on_feed_action` handles `"open"` by calling the callback with `(project_path, card.file_path)` and does not accept or reject.
- Window wires `_on_open_source` through `MainContent.open_source` with the active project path; no project → no-op.

### 2.4 `utils/image_paths.py`, `agent/llm/images.py`, `agent/llm/convert.py`, `agent/runtime.py` (feature 5)

Move the SPEC-20 logic out of the render path into a shared reader (no behavior change for `render/html.py`):

```python
# utils/image_paths.py
def read_image_data_uri(path: str) -> str | None:
    """Same extensions (png/jpg/jpeg/gif/webp), same 8 MiB cap, same
    is_path_in_allowed_roots containment, never raises. Returns a
    'data:<mime>;base64,...' URI or None."""
```

`render/html.py` `_local_image_uri(path)` now calls `read_image_data_uri(path)` and returns the result — display unchanged.

New `agent/llm/images.py` (stdlib only):

```python
import re
from utils.image_paths import read_image_data_uri

_IMAGE_FENCE = re.compile(r"```image[ \t]*\r?\n(.+?)\r?\n```", re.DOTALL | re.IGNORECASE)


def apply_image_parts(messages: list[dict], caller: str) -> list[dict]:
    """Return a new list; messages is not mutated.

    For each user message whose content is a str, split on _IMAGE_FENCE.
    A fence whose read_image_data_uri yields None becomes "[image omitted]".
    A successful read becomes a part.

    caller in {"openai", "openrouter", "zai"} -> content is a list of
    {"type":"text","text":...} / {"type":"image_url","image_url":{"url":<uri>}},
    at most 4 images per message (further fences -> "[image omitted]").

    caller == "anthropic" -> the same OpenAI-shaped list (the converter maps
    it; this function never emits Anthropic blocks).

    any other caller, including "minimax" and "" -> fences become
    "[image omitted]" and content stays a string.

    A user message with no fence / non-user roles / already-list content is
    copied unchanged."""
```

`convert_messages_for_anthropic`, `else` branch when `content` is a list: build blocks — a `{"type":"text","text": s}` part → `{"type":"text","text": s}`; a `{"type":"image_url",...}` part whose `url` starts with `data:image/` and contains `,` → split header/base64 and emit `{"type":"image","source":{"type":"base64","media_type": media_type, "data": b64}}`; a non-matching part is skipped. If the list yields zero blocks, append `{"role": role, "content": ""}`. No `json.loads` on the data URI; a missing comma skips that part. This work happens in `convert_messages_for_anthropic`, which is already the pure converter module.

`agent/runtime.py` `_call_llm_once`, at BOTH `caller_key` assignments (streaming `:3723` and non-streaming `:3821`):

```python
from agent.llm.images import apply_image_parts
messages = apply_image_parts(messages, caller_key)
```

Both `_call_llm_streaming` and `provider.call` receive the returned list. `Conversation.messages` stays strings (the task-card concat in `to_api_messages` runs before this function sees the wire list).

### 2.5 `utils/git_ops.py`, `ui/views/main_content.py`, `ui/window.py` (feature 8)

`utils/git_ops.py` — two new functions:

```python
def list_local_branches(project_path: str) -> GitResult:
    """stdout is newline-separated branch names; when head.is_detached the
    first line is '(detached HEAD)', then the branch names. Exception ->
    success=False, _safe_error."""


def checkout_branch(project_path: str, branch: str) -> GitResult:
    """Checkout a local branch name.

    Refuse when branch is not a single token matching [A-Za-z0-9._/-]+,
    contains '..', or when status_porcelain(project_path) is non-empty.
    Refusal is success=False and does not call git. Otherwise
    repo.git.checkout(branch). Exception -> _safe_error."""
```

`status_porcelain` already exists (`:416`) and returns `dict[str, str]`; a non-empty dict is dirty. `checkout_branch` wraps `status_porcelain` in `try/except Exception` and returns that error without checking out.

`ui/views/main_content.py` `update_project_settings`: replace the branch `Gtk.Label` (`:444-452`) with a frameless `Gtk.Button`, same markup, `clicked` → `self._on_branch_clicked()`; add a second frameless `Push` button → `self._on_push_clicked()`. Both callbacks are set from the window. When `project_name` is empty, the buttons are not built (existing early return stays).

`ui/window.py`:

- `_on_branch_clicked` — run `list_local_branches` on a daemon thread, `GLib.idle_add` the result, show a `Gtk.Popover` with one button per name that is not `"(detached HEAD)"`. Click runs `checkout_branch` on a worker (same monotonic-token pattern as `_resolve_branch_worker`), then the existing branch refresh (`_schedule_branch_refresh`). Failure sets the command-response text to `result.error`.
- `_on_push_clicked` — confirm dialog (`Gtk.MessageDialog`, same shape as `_on_stop_all_clicked`). Confirm runs `push(path, remote="origin", branch=current)` on a worker, where `current = get_branch(path).stdout`; a detached or failed branch aborts with the error text and never calls `push`. The dialog response handler returns after starting the thread (push never on the main thread). `push`'s existing refspec is unchanged.

### Files NOT changed

- `agent/runtime.py` `_coder_shell_allowed` and the coder `test_run` replace — SPEC-66, already shipped.
- `models/conversation.py` `to_api_messages` — image parts apply to the wire list only.
- `utils/env_security.get_scrubbed_env` — no new shell surface added by these features.
- `ui/feed/review.py` `handle_accept`/`handle_reject` and `utils/git_ops.stage_all`/`stage_paths` — push does not stage or commit.
- `ui/views/file_tree.py` gesture handling — the diff drawer stays on its existing route; only the activation path is re-pointed.

---

## 3. Data flow

### 3.1 UI-state restore (feature 1)

1. `MainWindow._build` finishes → `_apply_ui_state()`.
2. `utils/ui_state.load_ui_state()` → dict.
3. Widgets: `set_default_size`, three `set_position`, `set_current_page`.
4. Project: `os.path.isdir(last_project_path)` → `open_project`.
5. Solo: `solo_targets[name]` in `get_project_members(name)` → `set_solo_target`.
6. Window-close later: `_on_close_request` gathers → `save_ui_state`.

### 3.2 Source view (feature 3)

- File-tree activation → `_on_row_activated` → `_on_open_source(path)` → `MainContent.open_source(project_path, path)` → `SourceView.show_file`.
- Feed `open` action → `FeedHandler.on_feed_action` → `_on_open_source(project_path, card.file_path)` → same.

### 3.3 Images (feature 5)

- Build-turn: `Conversation.to_api_messages` string concat → `_call_llm_once` assigns `caller_key` → `apply_image_parts(messages, caller_key)` → provider `call`/`stream`; Anthropic path runs `convert_messages_for_anthropic` mapping.

### 3.4 Branch/push (feature 8)

- Branch button → `_on_branch_clicked` → daemon `list_local_branches` → idle_add popover → checkout click → worker `checkout_branch` → refresh.
- Push button → `_on_push_clicked` → confirm → worker `push` with `current = get_branch(path).stdout`.

---

## 4. File change summary

| File | Change | Lines | Risk |
|---|---|---|---|
| `utils/ui_state.py` | new | ~80 | Low |
| `ui/window.py` | h-pane attribute, `_apply_ui_state`, close gather, branch/push workers | ~120 | Medium |
| `ui/views/main_content.py` | `_chat_paned`, branch button + push button, `open_source` | ~70 | Medium |
| `ui/views/left_panel.py` | none (page index already exposed) | 0 | — |
| `ui/handlers/project_handler.py` | none (`set_solo_target`/`open_project` reused) | 0 | — |
| `ui/views/source_view.py` | new | ~70 | Medium |
| `ui/views/file_tree.py` | `_on_open_source` callback + activation branch | ~15 | Low |
| `ui/handlers/feed_handler.py` | `set_on_open_source` + `"open"` action | ~20 | Low |
| `render/feed_html.py` | `Open` button when `file_path` non-empty | ~5 | Low |
| `utils/image_paths.py` | `read_image_data_uri` extraction | ~15 | Low |
| `agent/llm/images.py` | new | ~60 | Low |
| `agent/llm/convert.py` | anthropic list-content mapping | ~25 | Low |
| `agent/runtime.py` | two `apply_image_parts` call sites | ~6 | Low |
| `utils/git_ops.py` | `list_local_branches`, `checkout_branch` | ~45 | Low |

**Files NOT changed** as listed in §2.5.

---

## 5. Implementation order

1. `utils/ui_state.py` (+ unit tests, no GTK) — verify pytest.
2. `agent/llm/images.py` + `utils/image_paths.read_image_data_uri` + `render/html.py` shim + convert + runtime call sites (+ tests) — verify image-unit tests.
3. `utils/git_ops.py` `list_local_branches`/`checkout_branch` (+ unit tests) — verify git-op tests.
4. `ui/views/source_view.py` (+ headless show_file tests the SPEC-67 §2.4 five-state matrix) — verify.
5. UI wiring: `main_content` (`_chat_paned`, buttons, `open_source`), `file_tree`, `feed_handler`, `feed_html`, `window` (state apply/close, branch/push workers) — verify window smoke + feature tests.
6. Acceptance rows R-68-1 … R-68-8 — full gate.

---

## 6. Acceptance criteria

Each row below is a testable outcome with a node under `tests/` and a mutation in `tests/mutations/`.

| Row | Outcome |
|---|---|
| R-68-1 | `load_ui_state` returns `{}` for missing file / non-dict / list / wrong types; clamps the numeric keys; rejects bool for numeric keys. |
| R-68-2 | `save_ui_state` then `load_ui_state` round-trips all seven keys; `ui-state.json` is created with mode 0o600. |
| R-68-3 | `show_file` returns the exact five reasons (`ok`/`missing`/`outside`/`binary`/`too_large`) for a 2 MB file, a NUL-first-512 file, an outside realpath, and a valid small file. |
| R-68-4 | Feed `Open` action on a card with `file_path` routes to `open_source` and does not accept/reject. |
| R-68-5 | `apply_image_parts` — 4-image cap, `[image omitted]` for a 5th fence/unreadable path; MiniMax/"" keep text and replace fences with the omission note; OpenAI family gets part list; user content already a list is copied unchanged. |
| R-68-6 | `convert_messages_for_anthropic` maps a list content to Anthropic text/image blocks; a part list with no viable block becomes an empty-content message; non-matching parts skipped. |
| R-68-7 | `list_local_branches` lists names (detached HEAD first line marker); `checkout_branch` refuses `..`/non-token/dirty, checks out a clean branch. |
| R-68-8 | `_on_push_clicked` aborts when `get_branch` is detached/failed; otherwise calls `push(path, "origin", <current>)` off the main thread after `Gtk.MessageDialog` confirm. |

---

## 7. Edge cases

| Case | Expected |
|---|---|
| `ui-state.json` is a list / corrupt | `load_ui_state` returns `{}`. |
| Width value is `true` | Dropped (bool is not an int). |
| Saved project path deleted | `open_project` not called; the rest of state applies. |
| Saved solo key removed from team | `set_solo_target` not called; room stays ALL. |
| `get_width()` returns 0 at close | Width/height not saved; previous ints kept. |
| Source file is 2 MB | `"too_large"`. |
| Source file NUL in first 512 bytes | `"binary"`; file not fully read. |
| Image fence path symlinks out | `is_path_in_allowed_roots` false → `[image omitted]`. |
| Five image fences, OpenAI caller | Four `image_url` parts; fifth `[image omitted]`. |
| User content already a list | `apply_image_parts` copies it; no fence parse inside parts. |
| Anthropic list with data URI missing `,` | That part skipped; empty list → empty-content message. |
| `get_branch` returns `(detached HEAD)` | Push is not called. |
| `status_porcelain` raises during checkout | `checkout_branch` returns `success=False`, no checkout. |
| `push` `info` empty | Existing `Exception` handler returns `success=False`. |
| Branch click while another worker in flight | Monotonic token discards the stale result. |

---

## 8. ARCHITECTURE.md updates required

- §3.21 (UI state) — document `utils/ui_state.py` and the seven persisted keys.
- §3.21 (source view) — document `ui/views/source_view.py` and the file-tree/feed open paths.
- §3.21 (model images) — document `agent/llm/images.py` and the `_call_llm_once` boundary.
- §3.21 (git) — document `list_local_branches`/`checkout_branch` and the new branch/push controls.
