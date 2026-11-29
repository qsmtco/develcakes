# ui/views/source_view.py — SPEC-68 §2.3 feature 3: read-only source view.

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Pango

import logging
import os

_logger = logging.getLogger(__name__)

# §2.3 — the read cap. A file larger than this is "too_large" and the body
# is never read (size is checked BEFORE any read).
_MAX_SOURCE_BYTES = 1_048_576

# Binary sniff window: NUL in the first 512 bytes means "binary"; only that
# much is read for the check, never the whole file.
_BINARY_SNIFF_BYTES = 512

# §2.3 reasons — the exact five-state contract of show_file.
REASON_OK = "ok"
REASON_MISSING = "missing"
REASON_OUTSIDE = "outside"
REASON_BINARY = "binary"
REASON_TOO_LARGE = "too_large"


class SourceView(Gtk.Box):
    """Read-only monospace source viewer (SPEC-68 §2.3).

    A ScrolledWindow wrapping an editable-off, monospace Gtk.TextView. The
    buffer is REPLACED on every show_file; this widget never writes to disk
    and never raises for the five documented reasons (it returns them).
    """

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)

        self._text_view = Gtk.TextView()
        self._text_view.set_editable(False)
        self._text_view.set_monospace(True)
        self._text_view.set_wrap_mode(Gtk.WrapMode.NONE)
        self._text_view.set_left_margin(8)
        self._text_view.set_right_margin(8)
        self._text_view.set_top_margin(6)
        self._text_view.set_bottom_margin(6)
        self._text_view.set_cursor_visible(False)

        scroll.set_child(self._text_view)
        self.append(scroll)

    def _set_text(self, text: str) -> None:
        """Replace the whole buffer with `text`."""
        buffer = self._text_view.get_buffer()
        buffer.set_text(text)

    def text(self) -> str:
        """Current buffer text (test/inspection aid; the view itself is
        read-only toward disk either way)."""
        buffer = self._text_view.get_buffer()
        return buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), False)

    def show_file(self, project_path: str, file_path: str) -> str:
        """Load file_path into the read-only TextView (SPEC-68 §2.3).

        Return "ok", "missing", "outside", "binary", or "too_large". Does
        not raise for these; OSError while reading is "missing" (logged).

        file_path may be absolute or project-relative. realpath must stay
        under realpath(project_path) via os.path.commonpath; ValueError →
        "outside". NUL in the first 512 bytes → "binary" (file not fully
        read). Size > 1_048_576 → "too_large" (checked BEFORE reading the
        body). utf-8 decode errors="replace" only after those checks. The
        buffer is replaced on each call. This widget never writes.
        """
        if not isinstance(project_path, str) or not project_path:
            reason = REASON_OUTSIDE
            _logger.warning("source view: empty project path")
            self._set_text(self._reason_text(reason))
            return reason

        root = os.path.realpath(project_path)
        target = file_path if os.path.isabs(file_path) else os.path.join(root, file_path)
        real = os.path.realpath(target)

        # Containment via commonpath (SPEC-67 §1 principle 3): ValueError
        # means the paths are on different drives (Windows) — outside.
        try:
            contained = os.path.commonpath([root, real]) == root
        except ValueError:
            contained = False
        if not contained:
            reason = REASON_OUTSIDE
            self._set_text(self._reason_text(reason))
            return reason

        try:
            size = os.path.getsize(real)
        except OSError as e:
            _logger.warning("source view: cannot stat %s: %s", file_path, e)
            reason = REASON_MISSING
            self._set_text(self._reason_text(reason))
            return reason

        # Size gate BEFORE reading the body.
        if size > _MAX_SOURCE_BYTES:
            reason = REASON_TOO_LARGE
            self._set_text(self._reason_text(reason))
            return reason

        # Binary sniff: read at most the first 512 bytes, never the whole
        # file (the size gate already bounded it, but the sniff window is
        # the contract — a >512-byte file with an early NUL must not be
        # fully read).
        try:
            with open(real, "rb") as fh:
                head = fh.read(_BINARY_SNIFF_BYTES)
        except OSError as e:
            _logger.warning("source view: cannot read %s: %s", file_path, e)
            reason = REASON_MISSING
            self._set_text(self._reason_text(reason))
            return reason

        if b"\x00" in head:
            reason = REASON_BINARY
            self._set_text(self._reason_text(reason))
            return reason

        try:
            with open(real, "r", encoding="utf-8", errors="replace") as fh:
                body = fh.read()
        except OSError as e:
            _logger.warning("source view: cannot read %s: %s", file_path, e)
            reason = REASON_MISSING
            self._set_text(self._reason_text(reason))
            return reason

        self._set_text(body)
        return REASON_OK

    @staticmethod
    def _reason_text(reason: str) -> str:
        """One-line reason text shown in the buffer for a non-ok result."""
        return f"Cannot open this file ({reason})."