# ui/views/canvases_surface.py — WebKit document of canvas cards (SPEC-72).
#
# Trimmed clone of FeedSurface's mechanism (feed_surface.py): same
# NO_WEBKIT gate, same register-False->raise shape, same LiveGuard
# fail-closed JS enable. Deliberate simplifications vs FeedSurface:
#   - full reload_html on every set_canvases (no patch machinery; the
#     list is small)
#   - no _load_in_flight epoch guard: rapid refreshes queue multiple
#     load_htmls and WebKit applies them in order (last wins), but a
#     load-failed on an earlier queued load can clear state a later load
#     needs. Cosmetic only — the next set_canvases repaints (audit BUG #11).
#   - load-failed / web-process-terminated: log + clear flag only, no
#     recovery machinery.
#
# Probe (feed_surface, WebKit 6.0): register_script_message_handler ->
# True; to_json(0) -> '{"action","slug","epoch"}' JSON. Detailed signal
# only ("script-message-received::canvases"); the undetailed signal
# doubles delivery.

from __future__ import annotations

import json
import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk

from render.canvases_html import render_canvases_document
from utils.config import get_env
from utils.live_guard import LiveGuard

logger = logging.getLogger(__name__)

if get_env("NO_WEBKIT"):
    WebKit = None
else:
    try:
        gi.require_version("WebKit", "6.0")
        from gi.repository import WebKit
    except (ValueError, ImportError):
        WebKit = None

_CANVAS_COLOR = "#1a1b26"


def _apply_canvas_color(webview) -> None:
    """Draw #1a1b26 before the page paints (feed_surface precedent).
    Must run before the first load_html; do not call again after a load."""
    rgba = Gdk.RGBA()
    if not rgba.parse(_CANVAS_COLOR):
        logger.error("canvas color %s did not parse", _CANVAS_COLOR)
        return
    try:
        webview.set_background_color(rgba)
    except Exception:
        logger.exception("set_background_color failed")


def create_canvases_surface(on_action):
    """A canvases document, or None when WebKit is off or the click
    channel fails. Replicates feed_surface's registration-failure shape:
    register returning False raises in __init__, caught here -> None."""
    if WebKit is None:
        return None
    try:
        return CanvasesSurface(on_action)
    except Exception:
        logger.exception("canvases surface unavailable")
        return None


class CanvasesSurface:
    """One WebKit document of canvas cards. The tab owns the meta list."""

    def __init__(self, on_action) -> None:
        self._on_action = on_action
        self._load_in_flight = False
        self._epoch = 0
        self._live_guard = None
        self._webview = WebKit.WebView()
        _apply_canvas_color(self._webview)
        self._webview.set_vexpand(True)
        self._webview.set_hexpand(True)
        self._webview.get_settings().set_enable_javascript(False)
        manager = self._webview.get_user_content_manager()
        if not manager.register_script_message_handler("canvases"):
            raise RuntimeError(
                "register_script_message_handler('canvases') returned False")
        manager.connect("script-message-received::canvases",
                        self._on_script_message)
        self._webview.connect("load-failed", self._on_load_failed)
        self._webview.connect("web-process-terminated",
                              self._on_web_process_terminated)
        self._live_guard = LiveGuard()
        self._live_guard.compile(self._on_live_guard_compiled)

    def _on_live_guard_compiled(self, content_filter) -> None:
        """Enable JS only once the filter is attached. FAIL-CLOSED,
        identical semantics to feed_surface: no filter / failed attach /
        raising set_enable_javascript all leave JS OFF (static cards)."""
        if (content_filter is None or self._live_guard is None
                or self._webview is None):
            logger.error(
                "canvases_surface: content-filter compile FAILED — "
                "canvases JS stays OFF")
            self._live_guard = None
            return
        if not self._live_guard.attach(self._webview):
            logger.error(
                "canvases_surface: live_guard attach returned False — "
                "canvases JS stays OFF")
            self._live_guard = None
            return
        try:
            self._webview.get_settings().set_enable_javascript(True)
        except Exception:  # noqa: BLE001
            logger.exception(
                "canvases_surface: could not enable JS after attach — "
                "document stays static")
            self._live_guard = None

    @property
    def webview(self):
        return self._webview

    @property
    def epoch(self) -> int:
        return self._epoch

    def set_canvases(self, metas: list[dict], epoch: int | None = None) -> None:
        """Full reload. `epoch` (from CanvasesTab) is stamped into the
        document script; a click from a superseded document carries the
        old epoch and the tab drops it (audit BUG #7)."""
        self._epoch += 1
        eff_epoch = self._epoch if epoch is None else epoch
        document = render_canvases_document(metas, epoch=eff_epoch)
        self._load_in_flight = True
        try:
            self._webview.load_html(document, "about:blank")
        except Exception:
            self._load_in_flight = False
            logger.exception("canvases load_html failed")

    def _on_load_failed(self, view, event, uri, error) -> bool:
        logger.error("canvases document load failed: %s", error)
        self._load_in_flight = False
        return False

    def _on_web_process_terminated(self, view, reason) -> None:
        logger.error("canvases web process terminated: %s", reason)
        self._load_in_flight = False

    def _on_script_message(self, manager, value) -> None:
        try:
            raw = value.to_json(0)
            data = json.loads(raw) if isinstance(raw, str) else None
        except Exception:
            logger.exception("canvases click payload was not JSON")
            return
        if not isinstance(data, dict):
            return
        action = data.get("action")
        slug = data.get("slug")
        if not isinstance(action, str) or not isinstance(slug, str):
            return
        epoch = data.get("epoch")
        if not isinstance(epoch, int) or isinstance(epoch, bool):
            epoch = None
        try:
            self._on_action(action, slug, epoch)
        except Exception:
            logger.exception("canvases action %s failed", action)
