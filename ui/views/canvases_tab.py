# ui/views/canvases_tab.py
# Canvases tab container (SPEC-72) — pure view for the Projects
# notebook's third sub-tab. No business logic beyond epoch bookkeeping:
# window injects the action callback; storage reads go through
# utils.canvas_store at refresh time (feed_tab lazy-import precedent).

import logging

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

logger = logging.getLogger(__name__)


class CanvasesTab(Gtk.Box):
    """
    Canvas-card document host for the Projects notebook's "Canvases" sub-tab.

    Layout:
      Gtk.Box (vertical)
        └── Gtk.ScrolledWindow (.canvases-scroll)
              └── WebKit webview (set by attach_html_surface)
    """

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.set_vexpand(True)

        self._surface = None
        self._on_canvas_action = None
        self._project_path: str | None = None
        # Epoch guard (audit BUG #7): bumped on open/close/refresh; the
        # surface stamps it into the document and clicks carrying an old
        # epoch are dropped — a stale painted card cannot open the new
        # project's same-slug canvas. A race guard, not a security
        # boundary (the document is app-generated, all fields escaped).
        self._epoch = 0

        scroll = Gtk.ScrolledWindow()
        scroll.add_css_class("canvases-scroll")
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        scroll.set_halign(Gtk.Align.FILL)
        scroll.set_valign(Gtk.Align.FILL)
        self._scroll = scroll
        # Pre-attach instant only (the page exists only inside the
        # open-project notebook); replaced by the webview on attach.
        scroll.set_child(Gtk.Label(label=""))
        self.append(scroll)

    # ── Wiring (window-owned) ──────────────────────────────────────────

    def set_on_canvas_action(self, cb) -> None:
        """Store the (action, slug) callback. Invoked from
        _handle_surface_action when a current-epoch card click arrives."""
        self._on_canvas_action = cb

    def attach_html_surface(self, on_action=None):
        """Swap the placeholder for a WebKit document. Idempotent.
        `on_action` defaults to this tab's epoch-checked forwarder."""
        if self._surface is not None:
            return self._surface
        from ui.views.canvases_surface import create_canvases_surface

        handler = on_action if on_action is not None else self._handle_surface_action
        surface = create_canvases_surface(handler)
        if surface is None:
            self._show_no_webkit()
            return None
        self._surface = surface
        self._scroll.set_child(surface.webview)
        self._scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        return surface

    def _show_no_webkit(self) -> None:
        label = Gtk.Label(label="Canvases require WebKit (unset NO_WEBKIT)")
        label.add_css_class("canvases-no-webkit")
        label.set_wrap(True)
        label.set_halign(Gtk.Align.CENTER)
        label.set_valign(Gtk.Align.CENTER)
        self._scroll.set_child(label)

    # ── Action routing (epoch-checked) ─────────────────────────────────

    def _handle_surface_action(self, action, slug, epoch=None) -> None:
        # Drop-on-None included (post-audit BUG #2): production documents
        # always stamp an int epoch, so a missing epoch is never legitimate.
        if epoch is None or epoch != self._epoch:
            return  # stale card from a superseded document
        cb = self._on_canvas_action
        if cb is None:
            return
        try:
            cb(action, slug)
        except Exception:
            logger.exception("canvases action %s failed", action)

    # ── Project lifecycle / refresh ────────────────────────────────────

    def on_project_opened(self, name, path) -> None:
        self._project_path = path
        self._epoch += 1
        self.refresh()

    def on_project_closed(self, name) -> None:
        self._project_path = None
        self._epoch += 1
        self.set_canvases([])

    def refresh(self) -> None:
        if self._project_path:
            from utils.canvas_store import list_canvases
            self.set_canvases(list_canvases(self._project_path))
        else:
            self.set_canvases([])

    def set_canvases(self, metas: list[dict]) -> None:
        if self._surface is not None:
            self._surface.set_canvases(metas, epoch=self._epoch)

    def show_empty_state(self) -> None:
        self.set_canvases([])

    @property
    def project_path(self) -> str | None:
        return self._project_path

    @property
    def epoch(self) -> int:
        return self._epoch
