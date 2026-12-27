"""SPEC-70: clipboard image paste into the chat input.

Plain, GTK_HEADLESS_SAFE: FakeGdk/FakeGtk/FakeFileIO/FakeBuffer
doubles injected into ClipPasteHandler — no widget is constructed.
The WIRE-SHAPE tests drive the REAL apply_image_parts /
convert_messages_for_anthropic with a real cache file the handler
wrote under pytest tmp (config_dir_fn injected — audit MEDIUM #5:
tmp is an allowed root in utils/image_paths).
"""

from __future__ import annotations

import hashlib
import os
import stat
from types import SimpleNamespace
from typing import ClassVar

import pytest

# GTK_HEADLESS_SAFE: this module constructs NO widgets (fakes only).
GTK_HEADLESS_SAFE = True

from ui.handlers.clip_paste_handler import (
    MAX_FENCES_PER_MESSAGE,
    MAX_PNG_BYTES,
    ClipPasteHandler,
    _RealFileIO,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_CTRL = 4  # Gdk.ModifierType.CONTROL_MASK value in the fake below
_KEY_V = ord("v")


class FakeBytes:
    """GLib.Bytes shape — save_to_png_bytes returns this, NOT bytes."""

    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


class FakeTexture:
    def __init__(self, data=_PNG):
        self._data = data

    def save_to_png_bytes(self):
        return FakeBytes(self._data)


class FakeFormats:
    def __init__(self, gtypes=(), mimes=()):
        self._gtypes = tuple(gtypes)
        self._mimes = tuple(mimes)

    def contain_gtype(self, gtype):
        return gtype in self._gtypes

    def contain_mime_type(self, mime):
        return mime in self._mimes


class FakeClipboard:
    def __init__(self, formats=None, texture="__default__", finish_error=None, sync_error=None):
        self.formats = formats or FakeFormats()
        self.sync_error = sync_error
        # Sentinel: texture=None is a REAL case (finish returned nothing).
        self.texture = FakeTexture() if texture == "__default__" else texture
        self.finish_error = finish_error
        self.read_calls = 0
        self.saved_callback = None

    def get_formats(self):
        return self.formats

    def read_texture_async(self, cancellable, callback, *args):
        # Real GTK4 PyGObject signature: read_texture_async(cancellable,
        # callback). The handler passes None cancellable.
        self.read_calls += 1
        if self.sync_error is not None:
            raise self.sync_error
        self.saved_callback = callback
        callback(self, object())

    def read_texture_finish(self, async_result):
        if self.finish_error is not None:
            raise self.finish_error if isinstance(self.finish_error, Exception) else Exception(str(self.finish_error))
        return self.texture


class FakeIter:
    def __init__(self, offset):
        self.offset = offset


class FakeBuffer:
    def __init__(self, text="", cursor=None):
        self.text = text
        self.cursor = len(text) if cursor is None else cursor

    def get_text(self, start, end, include_hidden):
        return self.text

    def get_start_iter(self):
        return FakeIter(0)

    def get_end_iter(self):
        return FakeIter(len(self.text))

    def get_insert(self):
        return SimpleNamespace(
            get_offset=lambda: self.cursor,
            # place_cursor semantics are on the buffer; unused by handler
        )

    def place_cursor(self, it):
        self.cursor = it.offset

    def create_mark(self, *a, **kw):
        raise AssertionError("create_mark must not be used")

    def insert_at_cursor(self, text):
        self.text = self.text[: self.cursor] + text + self.text[self.cursor :]
        self.cursor += len(text)


class FakeTextView:
    def __init__(self, buffer=None, clipboard=None):
        self._buffer = buffer or FakeBuffer()
        self._clipboard = clipboard
        self.controllers = []

    def get_buffer(self):
        return self._buffer

    def get_clipboard(self):
        return self._clipboard

    def add_controller(self, controller):
        self.controllers.append(controller)


class _FakeEventControllerKey:
    connections: ClassVar[list] = []

    def __init__(self):
        self.connected = []

    def connect(self, signal, handler):
        self.connected.append((signal, handler))
        _FakeEventControllerKey.connections.append((signal, handler))


class FakeGtk:
    EventControllerKey = _FakeEventControllerKey


class FakeGdk:
    KEY_v = _KEY_V
    KEY_V = ord("V")
    EVENT_STOP = True
    EVENT_PROPAGATE = False

    class ModifierType:
        CONTROL_MASK = _CTRL
        SHIFT_MASK = 1 << 2

    class MemoryTexture:
        pass

    class Texture:
        pass


class FakeFileIO:
    def __init__(self):
        self.files = {}
        self.written = []
        self.makedirs_calls = []
        self.modes = {}

    def makedirs(self, path, mode=0o700):
        self.makedirs_calls.append((path, mode))
        self.modes[path] = mode

    def exists(self, path):
        return path in self.files

    def write_bytes(self, path, data):
        self.written.append((path, data))
        self.files[path] = data
        self.modes[path] = 0o600


class FakeNudge:
    def __init__(self):
        self.texts = []

    def __call__(self, text):
        self.texts.append(text)


def _handler(view=None, clipboard=None, fileio=None, config_dir="/cfg", buffer_text=""):
    nudge = FakeNudge()
    if clipboard is None:
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,))
        )
    if view is None:
        view = FakeTextView(buffer=FakeBuffer(buffer_text), clipboard=clipboard)
    fileio = fileio or FakeFileIO()
    handler = ClipPasteHandler(
        main_content=SimpleNamespace(user_input=view),
        Gdk_module=FakeGdk,
        Gtk_module=FakeGtk,
        config_dir_fn=lambda: config_dir,
        fileio=fileio,
        nudge_fn=nudge,
    )
    handler.attach(view)
    return handler, view, clipboard, fileio, nudge


def _expected_path(data=_PNG, config_dir="/cfg"):
    digest = hashlib.sha256(data).hexdigest()[:16]
    return os.path.join(config_dir, "pasted-images", f"{digest}.png")


def _fence(path):
    return f"```image\n{path}\n```\n\n"


# ── 1. Format detection (audit HIGH #1 — real texture clipboard has
#     MemoryTexture gtype with EMPTY mimes) ─────────────────────────

class TestFormatDetection:
    def test_memorytexture_gtype_with_empty_mimes_is_consumed(self):
        # THE audit case: mime-only check would miss this.
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,))
        )
        handler, _view, clip, _fileio, _nudge = _handler(clipboard=clipboard)
        consumed = handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert consumed is True
        assert clip.read_calls == 1

    @pytest.mark.parametrize(
        "formats",
        [
            FakeFormats(gtypes=(FakeGdk.Texture,)),
            FakeFormats(mimes=("image/png",)),
            FakeFormats(mimes=("image/jpeg",)),
            FakeFormats(gtypes=(FakeGdk.MemoryTexture,), mimes=("image/png",)),
        ],
    )
    def test_each_recipe_arm_consumes(self, formats):
        clipboard = FakeClipboard(formats=formats)
        handler, _view, clip, _fileio, _nudge = _handler(clipboard=clipboard)
        assert handler._on_key_pressed(None, _KEY_V, 40, _CTRL) is True
        assert clip.read_calls == 1

    def test_ctrl_shift_v_also_consumes(self):
        handler, _view, clip, _fileio, _nudge = _handler()
        shifted = _CTRL | FakeGdk.ModifierType.SHIFT_MASK
        assert handler._on_key_pressed(None, ord("V"), 55, shifted) is True
        assert clip.read_calls == 1

    def test_plain_v_and_ctrl_other_key_propagate(self):
        handler, _view, clip, _fileio, _nudge = _handler()
        assert handler._on_key_pressed(None, _KEY_V, 40, 0) is False
        assert handler._on_key_pressed(None, ord("c"), 54, _CTRL) is False
        assert clip.read_calls == 0


# ── 5. Text paste unaffected (R-70-4 regression pin) ────────────────

class TestTextPasteUnaffected:
    def test_no_image_formats_propagates_and_calls_nothing(self):
        clipboard = FakeClipboard(formats=FakeFormats(mimes=("text/plain",)))
        handler, _view, clip, _fileio, _nudge = _handler(clipboard=clipboard)
        result = handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert result is False  # EVENT_PROPAGATE
        assert clip.read_calls == 0
        assert _fileio.written == []
        assert _fileio.makedirs_calls == []
        assert _nudge.texts == []
        assert _view.get_buffer().text == ""


# ── 2. Read → cache write → fence insertion ─────────────────────────

class TestReadCacheInsert:
    def test_happy_path_writes_cache_and_inserts_exact_fence(self):
        handler, view, _clip, fileio, nudge = _handler()
        assert handler._on_key_pressed(None, _KEY_V, 40, _CTRL) is True
        path = _expected_path()
        assert fileio.written == [(path, _PNG)]
        assert fileio.files[path] == _PNG
        assert view.get_buffer().text == _fence(path)
        assert nudge.texts == []

    def test_save_to_png_bytes_glib_bytes_shape_unwrapped(self):
        # FakeTexture returns FakeBytes (get_data) — the handler must
        # unwrap it; raw-bytes assumption would write the wrapper.
        handler, _view, _clip, fileio, _nudge = _handler()
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written[0][1] == _PNG
        assert isinstance(fileio.written[0][1], bytes)

    def test_cache_dir_and_file_modes(self):
        handler, _view, _clip, fileio, _nudge = _handler()
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        cache_dir = os.path.join("/cfg", "pasted-images")
        assert fileio.makedirs_calls == [(cache_dir, 0o700)]
        assert fileio.modes[_expected_path()] == 0o600

    def test_second_distinct_image_writes_its_own_file(self):
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            texture=FakeTexture(b"otherpng"),
        )
        handler, view, _clip, fileio, _nudge = _handler(clipboard=clipboard)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        path = _expected_path(b"otherpng")
        assert fileio.written == [(path, b"otherpng")]
        assert view.get_buffer().text == _fence(path)


class TestRealFileIO:
    """Real fileio defaults (modes are hard constants, not umask luck)."""

    def test_real_write_modes_and_bytes(self, tmp_path):
        config = str(tmp_path)
        handler = ClipPasteHandler(
            main_content=SimpleNamespace(),
            Gdk_module=FakeGdk,
            Gtk_module=FakeGtk,
            config_dir_fn=lambda: config,
            fileio=None,
            nudge_fn=FakeNudge(),
        )
        view = FakeTextView(buffer=FakeBuffer(""), clipboard=FakeClipboard())
        handler._attached_view = view
        path = handler._cache_png(_PNG)
        assert path == _expected_path(_PNG, config)
        with open(path, "rb") as fh:
            assert fh.read() == _PNG
        dir_mode = stat.S_IMODE(os.stat(os.path.join(config, "pasted-images")).st_mode)
        file_mode = stat.S_IMODE(os.stat(path).st_mode)
        assert file_mode == 0o600
        assert dir_mode & 0o700 == 0o700  # owner rwx; umask may strip group/other

    def test_real_write_failure_leaves_no_partial_file(self, tmp_path):
        # Atomic via tmp+replace: a crash-shaped failure (parent is a
        # file, so the tmp open fails) must leave NO partial target,
        # and a failed replace must not clobber prior good content.
        target = tmp_path / "img.png"
        target.write_bytes(b"prior-good")
        real = _RealFileIO()
        with pytest.raises(OSError):
            real.write_bytes(str(tmp_path / "blocker" / "img.png"), _PNG)
        assert target.read_bytes() == b"prior-good"
        assert not (tmp_path / "blocker").exists()
        # Successful write lands complete bytes at target, no tmp left.
        real.write_bytes(str(target), _PNG)
        assert target.read_bytes() == _PNG
        assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


# ── 3. Idempotence (HIGH #2 — hash-only name, no timestamp) ─────────

class TestIdempotence:
    def test_same_image_twice_same_path_one_write_two_fences(self):
        handler, view, _clip, fileio, _nudge = _handler()
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        path = _expected_path()
        assert fileio.written == [(path, _PNG)]  # second write is a no-op
        assert view.get_buffer().text == _fence(path) + _fence(path)

    def test_preexisting_cache_file_skips_write(self):
        fileio = FakeFileIO()
        path = _expected_path()
        fileio.files[path] = _PNG
        handler, view, _clip, fio, _nudge = _handler(fileio=fileio)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fio.written == []
        assert view.get_buffer().text == _fence(path)


# ── 4. Guards (R-70-5: refusals never write files or fences) ───────

class TestGuards:
    def test_oversized_png_refused_before_cache_write(self):
        big = b"x" * (MAX_PNG_BYTES + 1)
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            texture=FakeTexture(big),
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written == []
        assert fileio.makedirs_calls == []
        assert view.get_buffer().text == ""
        assert len(nudge.texts) == 1
        assert "too large" in nudge.texts[0]

    def test_exact_cap_is_accepted(self):
        at_cap = b"x" * MAX_PNG_BYTES
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            texture=FakeTexture(at_cap),
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert nudge.texts == []
        assert fileio.written[0][1] == at_cap
        assert view.get_buffer().text == _fence(_expected_path(at_cap))

    def test_fifth_fence_refused(self):
        existing = "".join(_fence(f"/tmp/img{i}.png") for i in range(MAX_FENCES_PER_MESSAGE))
        handler, view, _clip, fileio, nudge = _handler(buffer_text=existing)
        # cursor at end of buffer
        view.get_buffer().cursor = len(existing)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written == []
        assert view.get_buffer().text == existing
        assert len(nudge.texts) == 1
        assert "at most 4 images" in nudge.texts[0]

    def test_four_existing_fences_boundary_allows_no_fifth_but_three_allows(self):
        three = "".join(_fence(f"/tmp/img{i}.png") for i in range(3))
        handler, view, _clip, fileio, nudge = _handler(buffer_text=three)
        view.get_buffer().cursor = len(three)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert nudge.texts == []
        assert len(fileio.written) == 1

    @pytest.mark.parametrize(
        "text",
        [
            "@Coder look at this",
            "hello @Coder see?",
            "\n@Coder hi",
            "@",
            "@@",
            "@-bob",
            "a @ b",
        ],
    )
    def test_mention_present_nudges_and_no_fence(self, text):
        handler, view, _clip, fileio, nudge = _handler(buffer_text=text)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written == []
        assert view.get_buffer().text == text
        assert len(nudge.texts) == 1
        assert "@mention" in nudge.texts[0]

    def test_email_like_at_is_not_a_mention(self):
        handler, _view, _clip, fileio, nudge = _handler(buffer_text="mail me a@b.com")
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert nudge.texts == []
        assert len(fileio.written) == 1


# ── 6. Insertion helper contract ────────────────────────────────────

class TestInsertFence:
    def test_inserts_fence_plus_blank_line_at_cursor_mid_text(self):
        handler, view, _clip, _fileio, _nudge = _handler(buffer_text="hello world")
        view.get_buffer().cursor = 5  # mid-text
        handler.insert_image_fence("/tmp/x.png")
        expected = "hello" + _fence("/tmp/x.png") + " world"
        assert view.get_buffer().text == expected

    def test_cursor_lands_after_inserted_blank_line(self):
        handler, view, _clip, _fileio, _nudge = _handler(buffer_text="ab")
        view.get_buffer().cursor = 1
        handler.insert_image_fence("/tmp/x.png")
        assert view.get_buffer().cursor == 1 + len(_fence("/tmp/x.png"))


# ── 7. Async failure (never raise into the GTK loop) ────────────────

class TestAsyncFailure:
    def test_finish_raising_nudges_no_fence_no_raise(self):
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            finish_error=RuntimeError("clipboard vanished"),
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        # must not raise
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written == []
        assert view.get_buffer().text == ""
        assert len(nudge.texts) == 1

    def test_finish_returning_none_nudges_no_fence(self):
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            texture=None,
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        handler._on_texture_ready(clipboard, object())
        assert fileio.written == []
        assert view.get_buffer().text == ""
        assert len(nudge.texts) == 1

    def test_sync_read_raise_nudges_consumed_no_fence(self):
        # read_texture_async raising SYNCHRONOUSLY must not escape the GTK
        # loop: contained, nudged, and paste consumed (returns True).
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            sync_error=RuntimeError("clipboard disposed"),
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        result = handler._on_key_pressed(None, _KEY_V, 40, _CTRL)  # must not raise
        assert result is True
        assert fileio.written == []
        assert view.get_buffer().text == ""
        assert len(nudge.texts) == 1
        assert "Could not read the image from the clipboard." in nudge.texts[0]

    def test_empty_encode_nudges_no_fence(self):
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,)),
            texture=FakeTexture(b""),
        )
        handler, view, _clip, fileio, nudge = _handler(clipboard=clipboard)
        handler._on_key_pressed(None, _KEY_V, 40, _CTRL)
        assert fileio.written == []
        assert view.get_buffer().text == ""
        assert len(nudge.texts) == 1


# ── attach contract ─────────────────────────────────────────────────

class TestAttach:
    def test_attach_adds_one_controller_and_second_attach_noops(self):
        nudge = FakeNudge()
        view = FakeTextView(buffer=FakeBuffer(""), clipboard=FakeClipboard())
        handler = ClipPasteHandler(
            main_content=SimpleNamespace(user_input=view),
            Gdk_module=FakeGdk,
            Gtk_module=FakeGtk,
            config_dir_fn=lambda: "/cfg",
            fileio=FakeFileIO(),
            nudge_fn=nudge,
        )
        handler.attach(view)
        handler.attach(view)
        assert len(view.controllers) == 1
        signal, cb = view.controllers[0].connected[0]
        assert signal == "key-pressed"
        assert cb == handler._on_key_pressed

    def test_attach_none_is_noop(self):
        handler, _view, _clip, _fileio, _nudge = _handler()
        handler.attach(None)  # must not raise


# ── 9. Wire shape (R-70-2/3) — REAL apply/convert, handler-written file ──

class TestWireShape:
    def _handler_written_fence(self, tmp_path):
        config = str(tmp_path)
        clipboard = FakeClipboard(
            formats=FakeFormats(gtypes=(FakeGdk.MemoryTexture,))
        )
        view = FakeTextView(buffer=FakeBuffer(""), clipboard=clipboard)
        nudge = FakeNudge()
        handler = ClipPasteHandler(
            main_content=SimpleNamespace(user_input=view),
            Gdk_module=FakeGdk,
            Gtk_module=FakeGtk,
            config_dir_fn=lambda: config,
            fileio=None,  # REAL fileio — the wire tests read a real file
            nudge_fn=nudge,
        )
        handler.attach(view)
        assert handler._on_key_pressed(None, _KEY_V, 40, _CTRL) is True
        assert nudge.texts == []
        text = view.get_buffer().text
        path = _expected_path(_PNG, config)
        assert text == _fence(path)
        assert os.path.isfile(path)
        return text, path

    def test_r70_2_openai_wire_contains_image_url_part(self, tmp_path):
        from agent.llm.images import apply_image_parts

        text, _path = self._handler_written_fence(tmp_path)
        import base64

        out = apply_image_parts([{"role": "user", "content": text}], "openai")
        content = out[0]["content"]
        assert isinstance(content, list)
        parts = [p for p in content if p.get("type") == "image_url"]
        assert len(parts) == 1
        url = parts[0]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        assert url == "data:image/png;base64," + base64.b64encode(_PNG).decode("ascii")

    def test_r70_3_anthropic_wire_contains_image_block(self, tmp_path):
        from agent.llm.convert import convert_messages_for_anthropic
        from agent.llm.images import apply_image_parts

        text, _path = self._handler_written_fence(tmp_path)
        wire = apply_image_parts([{"role": "user", "content": text}], "anthropic")
        out = convert_messages_for_anthropic(wire)
        blocks = [b for b in out[0]["content"] if b.get("type") == "image"]
        assert len(blocks) == 1
        source = blocks[0]["source"]
        assert source["type"] == "base64"
        assert source["media_type"] == "image/png"
        import base64

        assert source["data"] == base64.b64encode(_PNG).decode("ascii")


# ── 8. Wiring smoke (plain half; xvfb half is Supervisor's) ──
# The handler-level attach is pinned above (TestAttach). The window
# construction site is static-pinned here so the plain battery proves
# the wiring exists without a display; the live xvfb smoke (real
# MainWindow build → exactly one controller on user_input) runs in
# the xvfb battery per the workorder.

class TestWindowWiringStaticPin:
    def test_window_constructs_and_attaches_clip_paste_once(self):
        import pathlib

        src = pathlib.Path(__file__).resolve().parents[1] / "ui" / "window.py"
        text = src.read_text(encoding="utf-8")
        assert text.count("ClipPasteHandler(") == 1
        assert "_clip_paste_handler.attach(self._main_content.user_input)" in text
        assert text.count("_clip_paste_handler.attach(") == 1
