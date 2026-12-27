"""SPEC-72: CanvasesTab epoch routing + LeftPanel third page + window open path."""

import threading

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from ui.views.canvases_tab import CanvasesTab
from ui.views.left_panel import LeftPanel
from utils.canvas_store import save_canvas


class _FakeSurface:
    def __init__(self):
        self.calls = []
        self.webview = Gtk.Label()

    def set_canvases(self, metas, epoch=None):
        self.calls.append((list(metas), epoch))


@pytest.fixture
def tab():
    t = CanvasesTab()
    t._surface = _FakeSurface()
    return t


def test_open_bumps_epoch_and_lists_project_canvases(tab, tmp_path):
    save_canvas(str(tmp_path), "chess", "<p>x</p>")
    tab.on_project_opened("p", str(tmp_path))
    assert tab.project_path == str(tmp_path)
    metas, epoch = tab._surface.calls[-1]
    assert epoch == tab.epoch == 1
    assert [m["slug"] for m in metas] == ["chess"]


def test_close_clears_list_and_bumps_epoch(tab, tmp_path):
    save_canvas(str(tmp_path), "chess", "<p>x</p>")
    tab.on_project_opened("p", str(tmp_path))
    tab.on_project_closed("p")
    assert tab.project_path is None
    metas, epoch = tab._surface.calls[-1]
    assert metas == []
    assert epoch == 2


def test_stale_epoch_click_dropped_current_forwarded(tab):
    seen = []
    tab.set_on_canvas_action(lambda a, s: seen.append((a, s)))
    tab.on_project_opened("p", "/nowhere")
    cur = tab.epoch
    tab._handle_surface_action("open", "chess", epoch=cur - 1)
    assert seen == []
    tab._handle_surface_action("open", "chess", epoch=cur)
    assert seen == [("open", "chess")]
    tab.on_project_closed("p")
    tab._handle_surface_action("open", "chess", epoch=cur)
    assert seen == [("open", "chess")]  # stale after close too


def test_callback_failure_swallowed(tab):
    def boom(_a, _s):
        raise RuntimeError("window died")

    tab.set_on_canvas_action(boom)
    tab._handle_surface_action("delete", "chess", epoch=tab.epoch)  # no raise


def test_attach_idempotent_and_no_webkit_label(tmp_path, monkeypatch):
    import ui.views.canvases_surface as surf_mod

    t = CanvasesTab()
    monkeypatch.setattr(surf_mod, "create_canvases_surface", lambda _h: None)
    assert t.attach_html_surface() is None
    child = t._scroll.get_child()
    # GTK4 ScrolledWindow wraps its child in a Viewport.
    if isinstance(child, Gtk.Viewport):
        child = child.get_child()
    assert isinstance(child, Gtk.Label)
    assert "WebKit" in child.get_text()


def test_attach_returns_same_surface_twice():
    t = CanvasesTab()
    fake = _FakeSurface()
    import ui.views.canvases_surface as surf_mod

    orig = surf_mod.create_canvases_surface
    surf_mod.create_canvases_surface = lambda _h: fake
    try:
        assert t.attach_html_surface() is fake
        assert t.attach_html_surface() is fake
    finally:
        surf_mod.create_canvases_surface = orig


# ── LeftPanel third page ─────────────────────────────────────────────

def test_left_panel_three_pages_and_reopen():
    panel = LeftPanel()
    win = Gtk.Window()
    win.set_child(panel)
    feed = Gtk.Box()
    canvases = CanvasesTab()
    try:
        panel.set_feed_tab(feed)
        panel.set_canvases_tab(canvases)
        assert panel.get_canvases_tab() is canvases
        panel.open_project_view(feed, canvases)
        nb = panel._projects_nested_notebook
        assert nb.get_n_pages() == 3
        def _tab_text(widget):
            if isinstance(widget, Gtk.Label):
                return widget.get_text()
            inner = widget.get_child()
            if inner is not None and hasattr(inner, "get_text"):
                return inner.get_text()
            return str(inner)

        labels = [
            _tab_text(nb.get_tab_label(nb.get_nth_page(i)))
            for i in range(3)
        ]
        assert labels == ["File Tree", "Feed", "Canvases"]
        panel.close_project_view()
        assert panel._projects_nested_notebook is None
        assert canvases.get_parent() is None  # unparented, reusable
        panel.open_project_view(feed, canvases)  # reopen works
        assert panel._projects_nested_notebook.get_n_pages() == 3
        panel.close_project_view()
    finally:
        win.destroy()


# ── Window canvas open path (main thread inline, audit BUG #1) ───────

class _FakeChatSurface:
    def __init__(self, live=True):
        self.live = live
        self.cleared = False
        self.live_calls = []
        self.messages = []

    def clear(self):
        self.cleared = True

    def is_live_enabled(self):
        return self.live

    def append_live(self, html, agent_name=None, fullbleed=False, **kw):
        assert "session_key" not in kw  # SPEC-71: never stamped
        self.live_calls.append((html, agent_name, fullbleed))
        return "live-1"

    def append_message(self, role, html, agent_name=None, **kw):
        self.messages.append((role, html, agent_name))


class _FakeMainContent:
    def __init__(self):
        self.created = []

    def create_chat_tab(self, key, label):
        self.created.append((key, label))


class _FakeHandler:
    def __init__(self, surface):
        self._surface = surface

    def surface_for_mount(self, key):
        return self._surface


class _FakeProjectHandler:
    def __init__(self, path=None):
        self._path = path

    def get_active_project_path(self):
        return self._path


def _bare_window(surface=None, project_path=None):
    from ui.window import MainWindow

    win = MainWindow.__new__(MainWindow)
    win._main_content = _FakeMainContent()
    win._chat_render_handler = _FakeHandler(surface)
    win._project_handler = _FakeProjectHandler(project_path)
    win._canvases_tab = CanvasesTab()
    win._canvases_tab._surface = _FakeSurface()
    win._command_texts = []
    win._on_command_text = lambda _sk, text: win._command_texts.append(text)
    return win


def test_canvas_open_html_main_thread_inline_live():
    surf = _FakeChatSurface(live=True)
    win = _bare_window(surf)
    assert threading.current_thread() is threading.main_thread()
    result = win._canvas_open_html("chess", "<p>board</p>")
    assert result.success is True
    assert result.output == "opened canvas chess"
    assert win._main_content.created == [("canvas:chess", "chess")]
    assert surf.cleared is True
    assert surf.live_calls == [("<p>board</p>", "chess", True)]


def test_canvas_open_html_degraded_static():
    surf = _FakeChatSurface(live=False)
    win = _bare_window(surf)
    result = win._canvas_open_html("chess", "<p>board</p>")
    assert result.success is True
    assert result.output == "opened canvas chess (scripts off)"
    assert len(surf.messages) == 1
    assert surf.live_calls == []


def test_canvas_open_html_surface_missing_errors():
    win = _bare_window(surface=None)
    result = win._canvas_open_html("chess", "<p>x</p>")
    assert result.success is False
    assert "did not mount" in result.error


def test_card_open_replays_stored_html(tmp_path):
    proj = str(tmp_path)
    save_canvas(proj, "chess", "<p>stored</p>")
    surf = _FakeChatSurface(live=True)
    win = _bare_window(surf, project_path=proj)
    win._on_canvas_action("open", "chess")
    assert surf.live_calls == [("<p>stored</p>", "chess", True)]


def test_card_open_missing_file_reports(tmp_path):
    surf = _FakeChatSurface(live=True)
    win = _bare_window(surf, project_path=str(tmp_path))
    win._on_canvas_action("open", "ghost")
    assert win._command_texts == ["canvas: could not read ghost"]
    assert surf.live_calls == []


def test_card_delete_removes_and_refreshes(tmp_path):
    proj = str(tmp_path)
    save_canvas(proj, "chess", "<p>stored</p>")
    win = _bare_window(_FakeChatSurface(), project_path=proj)
    win._canvases_tab.on_project_opened("p", proj)
    win._on_canvas_action("delete", "chess")
    assert win._canvases_tab._surface.calls[-1][0] == []
    # Idempotent: second delete still fine, no error bubble.
    win._on_canvas_action("delete", "chess")
    assert win._command_texts == []


def test_unknown_action_ignored(tmp_path):
    win = _bare_window(_FakeChatSurface(), project_path=str(tmp_path))
    win._on_canvas_action("explode", "chess")  # no raise, no bubble
    assert win._command_texts == []
