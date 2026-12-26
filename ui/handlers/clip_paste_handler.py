# ui/handlers/clip_paste_handler.py
# ClipPasteHandler — SPEC-70 clipboard image paste into the chat input.
#
# Ctrl+V/Ctrl+Shift+V on the input TextView: if the clipboard offers an
# image (audit-verified detection recipe: a real texture clipboard
# reports the GdkMemoryTexture gtype with EMPTY mimes, so mime-only
# checks miss it), consume the paste, materialize the texture to an
# app-owned cache PNG, and insert a ```image fence at the cursor.
# Without an image the key press propagates untouched — text paste is
# byte-identical to before. Everything after that (You-bubble render,
# wire image parts) is EXISTING fixed contract; this handler never
# touches it.
#
# Dependencies are injected (GLib/Gdk/Gtk modules, config dir, fileio,
# nudge_fn) so the whole flow is testable headlessly with fakes — no
# GTK import happens at module import time.

from __future__ import annotations

import hashlib
import logging
import os
import re

logger = logging.getLogger(__name__)

# Matches utils.image_paths._MAX_IMAGE_BYTES (this handler refuses
# BEFORE any cache write; the wire reader refuses again at send time —
# same single number, duplicated only to keep ui/ off utils policy
# internals; pinned by test against the shared cap).
MAX_PNG_BYTES = 8 * 1024 * 1024

# Mirrors agent/llm/images.py _MAX_IMAGES_PER_MESSAGE: a 5th fence in
# one draft can never reach the model, so refuse it at paste time.
MAX_FENCES_PER_MESSAGE = 4

_FENCE_RE = re.compile(r"```image[ \t]*\r?\n(.+?)\r?\n```", re.DOTALL | re.IGNORECASE)
# Any @ at start/after whitespace is a potential mention (parser treats
# bare @, @@, @-bob, "a @ b" as mentions too); a@b.com stays excluded.
_MENTION_RE = re.compile(r"(?:^|\s)@")

_STUCK_PREFIX = "[image paste failed]"


class _RealFileIO:
    """Default fileio: real os/builtins behind the injectable surface."""

    @staticmethod
    def makedirs(path, mode=0o700):
        os.makedirs(path, mode=mode, exist_ok=True)

    @staticmethod
    def exists(path):
        return os.path.exists(path)

    @staticmethod
    def write_bytes(path, data):
        # Atomic: write `<path>.tmp-<pid>` (same dir, 0o600 via fchmod —
        # os.open's mode is masked by umask), then os.replace. A crash
        # mid-write must never leave a truncated file at <path>, which
        # _cache_png's exists() idempotence would trust forever.
        tmp_path = f"{path}.tmp-{os.getpid()}"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fd = None
                fh.write(data)
        finally:
            if fd is not None:
                os.close(fd)
        try:
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


class ClipPasteHandler:
    """Intercept image Ctrl+V pastes on the chat input TextView.

    ``nudge_fn(text)`` renders a System bubble (window wires it to
    ``chat_render_handler.render_sync("System", ...)``); None disables
    nudges (failures then only log — never raise into the GTK loop).
    """

    def __init__(
        self,
        main_content,
        GLib_module=None,
        Gdk_module=None,
        Gtk_module=None,
        config_dir_fn=None,
        fileio=None,
        nudge_fn=None,
    ):
        self._mc = main_content
        self._GLib = GLib_module
        self._Gdk = Gdk_module
        self._Gtk = Gtk_module
        self._config_dir_fn = config_dir_fn
        self._fileio = fileio if fileio is not None else _RealFileIO()
        self._nudge_fn = nudge_fn
        self._attached_view = None
        self._controller = None

    # ── wiring ──────────────────────────────────────────────────────────

    def attach(self, text_view) -> None:
        """Attach ONE key controller to a TextView (the chat input).

        TextView-specific API: window attaches once to
        ``main_content.user_input``. A second call with the SAME view
        no-ops (no duplicate controllers).
        """
        if text_view is None:
            return
        if self._attached_view is text_view:
            return
        # Resolve lazily so a module can be built (and unit-tested with
        # fakes) without a display.
        gtk = self._Gtk or self._resolve("Gtk")
        controller = gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key_pressed)
        text_view.add_controller(controller)
        self._attached_view = text_view
        self._controller = controller

    # ── key handling ────────────────────────────────────────────────────

    def _on_key_pressed(self, controller, keyval, keycode, state):
        gdk = self._Gdk or self._resolve("Gdk")
        if gdk is None:
            return False
        if not self._is_paste_key(keyval, state):
            return False
        text_view = self._attached_view
        if text_view is None:
            return False
        clipboard = text_view.get_clipboard()
        if clipboard is None or not self._clipboard_has_image(clipboard):
            return False
        # Image offered: consume the paste (no default text paste) and
        # read the texture. False==EVENT_PROPAGATE convention is the
        # boolean signal protocol: True stops the event.
        try:
            clipboard.read_texture_async(None, self._on_texture_ready)
        except TypeError:
            # PyGObject signature variance: some stacks want the cancellable
            # positional (None), some accept the callback alone. Try the
            # two-arg form first (probed correct on this machine's GTK 4.14.5),
            # fall back to the one-arg call on older bindings.
            try:
                clipboard.read_texture_async(self._on_texture_ready)
            except Exception:
                logger.exception("[clip-paste] reading the clipboard image failed")
                self._nudge(f"{_STUCK_PREFIX} Could not read the image from the clipboard.")
            return True
        except Exception:
            # Sync raise (e.g. clipboard disposed between detection and
            # read): failures normally arrive in the callback, but this
            # call site must not raise into the GTK loop either. Return
            # True — False would let GTK text-paste the image payload.
            logger.exception("[clip-paste] reading the clipboard image failed")
            self._nudge(f"{_STUCK_PREFIX} Could not read the image from the clipboard.")
        return True

    def _is_paste_key(self, keyval, state) -> bool:
        gdk = self._Gdk or self._resolve("Gdk")
        if gdk is None:
            return False
        if keyval not in (getattr(gdk, "KEY_v", None), getattr(gdk, "KEY_V", None)):
            return False
        ctrl = getattr(gdk.ModifierType, "CONTROL_MASK", 0)
        return bool(state & ctrl)

    def _clipboard_has_image(self, clipboard) -> bool:
        """The audit-verified detection recipe (SPEC-70 §2.2, HIGH #1)."""
        gdk = self._Gdk or self._resolve("Gdk")
        try:
            formats = clipboard.get_formats()
        except Exception:
            logger.debug("[clip-paste] get_formats failed", exc_info=True)
            return False
        if formats is None:
            return False
        checks = []
        for gtype_name in ("MemoryTexture", "Texture"):
            gtype = getattr(gdk, gtype_name, None) if gdk is not None else None
            if gtype is not None:
                checks.append(lambda f=formats, g=gtype: f.contain_gtype(g))
        checks.append(lambda f=formats: f.contain_mime_type("image/png"))
        checks.append(lambda f=formats: f.contain_mime_type("image/jpeg"))
        for check in checks:
            try:
                if check():
                    return True
            except Exception:
                logger.debug("[clip-paste] format check failed", exc_info=True)
        return False

    # ── async read ──────────────────────────────────────────────────────

    def _on_texture_ready(self, clipboard, async_result) -> None:
        """read_texture_async callback. MUST NEVER raise into the loop."""
        try:
            texture = clipboard.read_texture_finish(async_result)
        except Exception:
            logger.exception("[clip-paste] reading the clipboard image failed")
            self._nudge(f"{_STUCK_PREFIX} Could not read the image from the clipboard.")
            return
        if texture is None:
            self._nudge(f"{_STUCK_PREFIX} The clipboard image could not be read.")
            return
        data = self._texture_png_bytes(texture)
        if data is None:
            return  # _texture_png_bytes already nudged
        self._handle_png_bytes(data)

    def _texture_png_bytes(self, texture) -> bytes | None:
        try:
            encoded = texture.save_to_png_bytes()
            data = encoded.get_data() if hasattr(encoded, "get_data") else encoded
        except Exception:
            logger.exception("[clip-paste] encoding the pasted image failed")
            self._nudge(f"{_STUCK_PREFIX} Could not encode the clipboard image as PNG.")
            return None
        if not data:
            self._nudge(f"{_STUCK_PREFIX} The clipboard image encoded to nothing.")
            return None
        return bytes(data)

    # ── guards + cache + insertion ──────────────────────────────────────

    def _handle_png_bytes(self, data: bytes) -> None:
        text_view = self._attached_view
        if text_view is None:
            return
        buffer = text_view.get_buffer()
        if buffer is None:
            return
        current = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        if len(_FENCE_RE.findall(current)) >= MAX_FENCES_PER_MESSAGE:
            self._nudge(
                f"{_STUCK_PREFIX} This message already holds "
                f"{MAX_FENCES_PER_MESSAGE} images — the model sees at most "
                f"{MAX_FENCES_PER_MESSAGE} images per message. "
                "Send this draft first, then paste."
            )
            return
        if _MENTION_RE.search(current):
            self._nudge(
                f"{_STUCK_PREFIX} Images cannot ride an @mention in v1 — "
                "send the image in its own message."
            )
            return
        if len(data) > MAX_PNG_BYTES:
            self._nudge(
                f"{_STUCK_PREFIX} That image is too large "
                f"({len(data)} bytes; limit {MAX_PNG_BYTES}). "
                "Paste a smaller image."
            )
            return

        path = self._cache_png(data)
        if path is None:
            return  # _cache_png already nudged
        self.insert_image_fence(path)

    def _cache_png(self, data: bytes) -> str | None:
        """Write *data* under <config>/pasted-images/<sha256[:16]>.png.

        Idempotent: identical bytes → identical path, written once.
        """
        config_dir_fn = self._config_dir_fn
        if config_dir_fn is None:
            from utils.config import get_config_dir

            config_dir_fn = get_config_dir
        cache_dir = os.path.join(config_dir_fn(), "pasted-images")
        try:
            self._fileio.makedirs(cache_dir, mode=0o700)
        except Exception:
            logger.exception("[clip-paste] creating the paste cache dir failed")
            self._nudge(f"{_STUCK_PREFIX} Could not create the image cache folder.")
            return None
        digest = hashlib.sha256(data).hexdigest()[:16]
        path = os.path.join(cache_dir, f"{digest}.png")
        try:
            if self._fileio.exists(path):
                return path
            self._fileio.write_bytes(path, data)
        except Exception:
            logger.exception("[clip-paste] writing the pasted image failed")
            self._nudge(f"{_STUCK_PREFIX} Could not save the pasted image.")
            return None
        return path

    def insert_image_fence(self, path: str) -> None:
        """Insert ```image fence + blank line at the cursor (mid-text safe)."""
        text_view = self._attached_view
        if text_view is None:
            return
        buffer = text_view.get_buffer()
        if buffer is None:
            return
        fence = f"```image\n{path}\n```\n\n"
        buffer.insert_at_cursor(fence)

    # ── nudges ──────────────────────────────────────────────────────────

    def _nudge(self, text: str) -> None:
        if self._nudge_fn is None:
            logger.warning("[clip-paste] %s", text)
            return
        try:
            self._nudge_fn(text)
        except Exception:
            logger.exception("[clip-paste] nudge callback failed")

    # ── lazy gi resolution ──────────────────────────────────────────────

    @staticmethod
    def _resolve(name):
        """Real gi.repository module, or None when unavailable (headless)."""
        try:
            import gi

            gi.require_version("Gtk", "4.0")
            from gi.repository import Gdk, Gtk

            return {"Gdk": Gdk, "Gtk": Gtk}[name]
        except Exception:
            logger.debug("[clip-paste] gi.repository.%s unavailable", name, exc_info=True)
            return None
