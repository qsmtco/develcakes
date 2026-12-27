# SPEC-70: CLIPBOARD IMAGE PASTE INTO CHAT (Draft v3 — audited + fix-round spec)

Status: v3 — post-implementation audit 2026-12-26 (0 CRITICAL / 0 HIGH / 3 MEDIUM / 5 LOW; MEDIUMs dispatched to fix-round) — in fix-round
Date: 2026-12-26 (v1/v2/v3)
Owner: Supervisor
Basis: read-only investigation `.crabcakes/reports/2026-12-26-image-paste-investigation.md` (2026-12-26), PM request 2026-12-26; audit report `.crabcakes/debugger_audit_spec70.md`

## 0. Summary

Paste an image into the chat input; it is materialized to an app-owned cache file and inserted into the input buffer as the existing SPEC-20 ``` ```image ``` ``` fence. On send, the fence renders inline in the You-bubble (existing SPEC-20 display path) and is delivered to vision-capable models as genuine provider image parts (existing SPEC-68 wire path). No agent tool, no save/read round-trip by the model: the fence→parts transform happens at the `_call_llm_once` boundary, invisible to the agent.

The entire display and wire pipeline already exists (verified 2026-12-26 against `ec9ed372`). This spec adds ONE input-side component and its wiring. No runtime, provider, render, or policy changes.

## 1. Non-goals

- No changes to `agent/llm/images.py`, `agent/llm/convert.py`, `render/html.py`, `utils/image_paths.py`, or `agent/runtime.py`. Their behavior is fixed contract.
- No image editing, compression, or re-encoding beyond what GDK itself does.
- No Telegram-bridge delivery of pasted images (text-only bridge; out of scope).
- No drag-and-drop or file-attach button in v1 (single insertion helper is designed so both can be added later without rework).
- No paste support outside the chat input TextView.

## 2. Design

### 2.1 New module: `ui/handlers/clip_paste_handler.py`

A plain class, GTK-constructible with `__new__` in tests, constructed with explicit dependencies (no import-time GTK work beyond the `gi` module objects passed in). Mirrors the MediaHandler wiring pattern.

```
class ClipPasteHandler:
    def __init__(self, main_content, GLib_module=None, Gdk_module=None,
                 config_dir_fn=None, fileio=None): ...
```

- `main_content`: for `user_input` TextView access (main_content exposes `user_input` property at `ui/views/main_content.py:70-72`).
- `Gdk_module` / `GLib_module`: injected for headless tests; defaults to the real `gi.repository` imports.
- `config_dir_fn`: defaults to `utils.config.get_config_dir`; injectable.
- `fileio`: a tiny namespace with `write_bytes`, `exists`, `makedirs` — injectable for tests; defaults to real `os`/builtins.

### 2.2 Paste interception (v2 — corrected per Debugger pre-flight audit 2026-12-26, HIGH #1)

Attach a `Gtk.EventControllerKey` to the input TextView (set via a public `attach(text_view)` method so window wiring owns timing):

- On key-press matching Ctrl+V (Ctrl+Shift+V behaves identically — verified: GTK4 binds both to `paste-clipboard`; there is no plain-text paste variant to preserve), check `text_view.get_clipboard()` for image content.
- **Detection recipe (verified executed on GTK 4.14.5):** a real texture clipboard reports the `[GdkMemoryTexture]` gtype with EMPTY mimes, so `contain_mime_type("image/png")` alone returns False and must NOT be the sole check. The check is: `formats.contain_gtype(Gdk.MemoryTexture)` OR `formats.contain_gtype(Gdk.Texture)` OR `formats.contain_mime_type("image/png")` OR `formats.contain_mime_type("image/jpeg")`. `intersect`/`new_for_mime_type`/`GDK_MEMORY_TEXTURE` do not exist on this GTK and are not used.
- If an image is offered: consume the paste (return `Gdk.EVENT_STOP`), read the image, insert the fence. If no image offered: return `Gdk.EVENT_PROPAGATE` and let GTK's default text paste run — the text-paste path must be byte-identical to today's behavior.
- The context-menu paste (right-click → Paste) is NOT intercepted in v1 — documented limitation; Ctrl+V is the primary path. (The `paste-clipboard` signal alternative was rejected: blocking it risks breaking text paste; the keybind is the least invasive.)

### 2.3 Image read (v2 — corrected per audit MEDIUM #3/#4)

- Primary: `clipboard.read_texture_async(None, callback)` → `Gdk.Texture` → `texture.save_to_png_bytes()` → **`GLib.Bytes`** (use `.get_data()` for the raw bytes — verified: the method returns `GLib.Bytes`, not `bytes`; `read_bytes_async` does NOT exist on `Gdk.Clipboard` and is not used). **Signature note (runtime-probed 2026-12-26, GTK 4.14.5/PyGObject): the PyGObject binding takes `(cancellable, callback)` — the callback alone raises `TypeError: argument cancellable: Expected Gio.Cancellable, but got method`. The handler passes `None` cancellable first and falls back to the one-arg form on older binding stacks.
- `read_texture_finish` may raise or return an error — handle both with a System nudge and no insertion; the async callback must not raise into the GTK loop.
- All formats are normalized to PNG (single accepted media type on the wire; `read_image_data_uri` accepts `.png`).
- The 8 MiB guard applies to the ENCODED PNG bytes AFTER `save_to_png_bytes()` — the decode+encode necessarily happens in RAM first (audit: "refuse before writing" was misleading; refuse before any CACHE WRITE, not before decode). A large-JPEG→PNG-growth refusal is expected and nudged.

### 2.4 Cache write

- Directory: `<get_config_dir()>/pasted-images/` (created lazily, mode 0o700 for the dir, 0o600 for files).
- Filename: `<sha256[:16]>.png` — **content-hash ONLY, no timestamp** (v2 per audit HIGH #2: a `<ts>_<hash>` name breaks idempotence — identical bytes pasted twice get different names; hash-only makes double-paste write once and yield the same stable path).
- Size guard: 8 MiB on the encoded PNG bytes, refused with a System-bubble nudge BEFORE any cache write (matches `read_image_data_uri`'s cap at `utils/image_paths.py`).
- The path is under `$HOME` → inside the existing allowed roots (`utils/image_paths.is_path_in_allowed_roots`) → `read_image_data_uri` accepts it with zero policy change. No new root, no policy change (spec contract).
- **Known limitation (audit MEDIUM #5, documented):** an XDG_CONFIG_HOME redirect outside `$HOME`//tmp (e.g. `/var/tmp/x`) leaves the allowed roots, so the fence would render `[image omitted]` on the display path. This is exactly the situation in TEST ISOLATION — tests that redirect XDG must place the config dir under pytest's tmp (under `/tmp`, an allowed root) or inject `config_dir_fn` pointing at a tmp path. Production default (`~/.config/develcakes`) is always under `$HOME`. Fixing the roots policy is a §1 non-goal in v1.

### 2.5 Fence insertion

Insert at the cursor position in the input buffer:

```image
<absolute cache path>
```

followed by a blank line so the user can type a caption. Insertion uses the same buffer API the input already uses; no re-render of the input needed (it's plain text in the TextView).

- If the buffer already contains 4 image fences, insert a System-bubble nudge instead of a 5th fence ("the model sees at most 4 images per message") — mirrors the wire's `_MAX_IMAGES_PER_MESSAGE = 4`.
- Deletable by the user like any text (it IS text). No preview inside the input box in v1; the preview appears in the You-bubble after send.

### 2.6 Send path — UNCHANGED (contract restated; v2 notes the @mention exception per audit MEDIUM #6)

`ChatHandler.on_send` → `_send_local` → `ARH.send_to_special_agent` → runtime `_run_loop` `add_user_message(text)` (`agent/runtime.py:2216`). Fences flow verbatim. Then:
- You-bubble: `render_async("You", ...)` → `render/html.py:297-302` fence branch → inline `data:` image (SPEC-20).
- Wire: `apply_image_parts(messages, caller_key)` at `agent/runtime.py:3950/3986` → OpenAI `image_url` parts (openai/openrouter/zai) or Anthropic base64 blocks via `convert.py` (SPEC-68); non-vision callers degrade to `[image omitted]`.

**Known limitation (v2, executed evidence; post-audit amendment 2026-12-26):** the `@mention` fan-out path (`ui/handlers/command_handler.py:223` — `clean_text = " ".join(remaining)`) collapses the multi-line fence into one line, so the wire fence regex never matches and the image is not delivered on mentions. Fixing the mention parser is OUT OF SCOPE for v1. The paste handler nudges when the draft contains any `@` at start or after whitespace (`(?:^|\s)@` — matching the parser's broader mention notion: bare `@`, `@@`, `@-bob`, `a @ b` all count). This reduces the silent-failure modes to one: paste first, then type the mention — the paste-time guard cannot see the future, and a send-time guard is out of scope. Documented residual, not "impossible".

The gate, prose lint, token estimation, compaction, and persistence see only short fence text (~60 chars per image).

### 2.7 Wiring

In `ui/window.py`, next to the MediaHandler wiring:
1. Construct `ClipPasteHandler(main_content=self._main_content, ...)`.
2. Call `attach(main_content.user_input)` after the input exists.
3. System-nudge rendering goes through the existing `chat_render_handler.render_sync("System", ...)` idiom (same as chat_handler's `_show_stop_text`).

### 2.8 Testing strategy

New `tests/test_spec70_clip_paste.py` — plain, `GTK_HEADLESS_SAFE`, faking GTK objects with `__new__`/`SimpleNamespace` per house pattern:

1. **Format detection**: fake clipboard with/without image formats → paste consumed/propagated (2 tests).
2. **Read → cache write → fence insertion**: fake `Gdk.Texture` whose `save_to_png_bytes()` returns a fake `GLib.Bytes` (with `get_data()`), fake fileio → asserts the cache file bytes, the 0o600/0o700 modes, the hash-only `<sha256[:16]>.png` name, and the exact fence text at the cursor (2 tests).
3. **Idempotence**: same image pasted twice → same path, second write is a no-op (1 test).
4. **Guards**: >8 MiB refused with nudge, file never written; 5th fence refused with nudge; `@mention` present → nudge, no fence (3 tests).
5. **Text paste unaffected**: no image formats → `EVENT_PROPAGATE`, handler calls nothing (1 test).
6. **Insertion helper contract**: `insert_image_fence(path)` inserts fence + trailing blank line at cursor, works mid-text (1 test).
7. **Async failure**: `read_texture_finish` raising/returning error → System nudge, no exception into the loop, no fence (2 tests).
8. **Wiring**: window-level smoke under xvfb (existing `test_window_*` family) — attach called once, no duplicate controllers (1 xvfb test).
9. **Wire shape (R-70-2/3)**: drive the REAL `apply_image_parts`/`convert_messages_for_anthropic` with a real cache file written by the handler's own code path (config dir injected under pytest tmp — audit MEDIUM #5) (2 tests).

Mutation/row: register acceptance rows per the gate's convention if rows are added for this feature (owner: Supervisor at integration; nodes named above).

### 2.9 Acceptance criteria

- R-70-1: Pasting a PNG image into the chat input, sending, shows the image inline in the You-bubble. (render path — existing tests + new integration assertion.)
- R-70-2: For a vision-capable caller (openai), the outgoing wire message contains `{"type":"image_url"}` with a `data:image/png;base64` URL built from the pasted file. (Drive `apply_image_parts` directly on a message containing the fence with the cache path.)
- R-70-3: For anthropic caller, `convert_messages_for_anthropic(apply_image_parts(...))` emits `{"type":"image","source":{"type":"base64","media_type":"image/png",...}}`.
- R-70-4: Non-image Ctrl+V pastes text exactly as before (regression pin).
- R-70-5: Refusals (size, count) surface as System bubbles and never write files or fences.
- R-70-6: The model never receives a path it must tool-read; parts are attached at the wire boundary (asserted by R-70-2/3 shape, no tool-call needed).

## 3. Risks / open questions (v2 — API risks resolved by audit execution on GTK 4.14.5)

- ~~GDK4 API variance~~ RESOLVED: `read_texture_async(None, callback)` + `save_to_png_bytes()` (returns `GLib.Bytes`, `.get_data()`) verified executed against the LIVE clipboard on the real Wayland display; `read_bytes_async` does not exist. The original one-arg form raised TypeError on the user's machine (2026-12-26 live failure) — see §2.3 signature note.
- **JPEG→PNG growth**: a large JPEG re-encoded as PNG may exceed 8 MiB where the source did not. Accepted: refuse at the guard with the nudge; the user can paste a smaller image. (Alternative — sniffing source mime and keeping original bytes — rejected: `read_image_data_uri`'s extension list is the single policy; PNG-only keeps one media type.)
- **Context-menu paste** not intercepted in v1 (documented; Ctrl+V primary).
- **@mention fence collapse** (audit MEDIUM #6): documented limitation + paste-time nudge (§2.6). Fixing the mention parser is out of scope.
- **XDG-redirect roots gap** (audit MEDIUM #5): documented limitation (§2.4); production default unaffected; tests inject tmp config dirs.

## 4. Implementation order

1. `ui/handlers/clip_paste_handler.py` (detection, read, cache write, insertion) — the hard part.
2. Tests (fake GTK) for the handler.
3. Window wiring + xvfb smoke.
4. Wire-shape assertions (R-70-2/3) driving the REAL `apply_image_parts`/`convert` with a real cache file.
5. Docs: ARCHITECTURE.md §3.21z-series entry + knowledge/features.md note.
