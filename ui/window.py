# ui/window.py
# Main application window — assembles left panel and main content.
#
# ── Handler Organization ────────────────────────────────────────────────────────
# All callback handlers are defined as private methods on this class.
# They are grouped by subsystem:
#   _setup_keyboard_shortcuts  — keyboard input
#   _on_prompt_selected        — prompt library
#   _on_stt_*                 — speech-to-text
#   _on_improve_*             — moved to MediaHandler (Phase 4)
#   _on_stt_*                 — moved to MediaHandler (Phase 4)
#   _on_project_*             — project tab management
#   ChatHandler               — owns send/fan-out/routing (Phase 1)
#   MediaHandler              — owns STT + improve (Phase 4)
#
# Thread safety: GTK calls from background threads MUST go through GLib.idle_add().
# This applies to: _on_improve_result, _on_stt_partial, and any other
# callback that may fire from a background thread (marshal via GLib.idle_add).
#
# Project fan-out: _on_send checks if current tab is "project:<name>".
# If so, it calls load_members() and sends to each member independently.
# Responses from agents are routed back to the project tab via _agent_to_project lookup.

import logging
import os
import threading
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from agent.tools import ToolResult

import gi

logger = logging.getLogger(__name__)
# Require GTK 4.0 — must be called before importing Gtk
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, Gio, GLib

# Import UI components
from ui.views.left_panel import LeftPanel
from ui.views.activity_pill import ActivityPillAdapter
from ui.views.main_content import MainContent
from ui.views.agent_dashboard import AgentDashboard
from ui.handlers.chat_handler import ChatHandler
from ui.handlers.file_tree_handler import FileTreeHandler
from ui.handlers.media_handler import MediaHandler
from ui.handlers.clip_paste_handler import ClipPasteHandler
from ui.handlers.project_handler import ProjectHandler
from ui.handlers.activity_handler import ActivityHandler
from ui.handlers.collab_handler import CollabHandler
from ui.handlers.session_handler import SessionHandler

from ui.wiring import set_active_project_path, clear_active_project_path
from utils.project_awareness import seed_project_prompts

from utils.config import COMMAND_PREFIX
from utils.ui_state import load_ui_state, save_ui_state


class MainWindow(Gtk.ApplicationWindow):
    """Main window for the develcakes application."""

    def __init__(self, application):
        super().__init__(application=application, title="DevelCakes")
        self.set_default_size(800, 600)

        # Connect realize signal — set_icon_list requires a valid surface
        self.connect("realize", self._on_realize)

        # SPEC-UI-RESPONSIVENESS-2 Phase 1: flush the background feed writer
        # before the window destroys. No other close-request handler exists on
        # MainWindow (the ones in views/ belong to separate windows).
        self.connect("close-request", self._on_close_request)

        # Chat handler — owns message sending, fan-out, and response routing (Phase 1)
        self._chat_handler = None
        # Media handler — owns STT + improve (Phase 4)
        self._media_handler = None
        # Clip-paste handler — SPEC-70: Ctrl+V image paste into the input
        self._clip_paste_handler = None
        # Input toolbar handler — owns find/replace, spell check, file I/O (Phase 5)
        self._input_toolbar_handler = None
        # AgentRuntime handler — owns special agent runtimes (Phase 1.4)
        self._agent_runtime_handler = None
        # Agent Dashboard (SPEC-AGENT-DASHBOARD) — constructed in _build();
        # the confirm dialog ref keeps the Clear dialog alive while open.
        self._agent_dashboard = None
        self._clear_agent_dialog = None
        # Agent-to-project routing table — shared between ProjectHandler (writes) and ChatHandler (reads)
        from models import AgentRoutingTable
        self._agent_to_project = AgentRoutingTable()

        # Collab handler — owns collaboration command logic (Phase 7)
        self._collab_handler = None
        # Session handler — owns session switching logic (Phase 7)
        self._session_handler = None

        # ── Project settings bar — branch refresh state (SPEC-...-FIX-3 §2.2) ──
        # Cache keyed by project_path — a switch A->B->A reuses A's cached branch.
        # Round 2 BUG #2/#7 + Round 3 BUG #5.
        self._cached_branch_by_path: dict[str, str] = {}   # {project_path: branch_name}
        self._branch_request_token: int = 0           # monotonic request id (BUG #7)
        self._branch_active_token: int | None = None  # token of in-flight worker (BUG #2)
        self._branch_request_path: str | None = None  # project path captured at schedule time (BUG #2)

        # SPEC-68 §2.5: branch popover + push. Same monotonic-token guard as
        # the branch refresh: a popover click whose request token has been
        # superseded (project switched/closed meanwhile) is discarded.
        self._branch_popover: object | None = None    # current Gtk.Popover (or None)
        self._checkout_request_token: int = 0         # monotonic id per checkout request
        self._push_dialog: object | None = None       # confirm dialog ref (dialog lifetime)

        # SPEC-52 timer scheduler state — armed GLib source id per timer id.
        self._timer_sources: dict[str, object] = {}
        self._timer_lock = threading.Lock()

        self._build()
        self._setup_keyboard_shortcuts()

    def _on_close_request(self, *args) -> bool:
        """Flush the background feed writer and drop the bridge before the
        window destroys."""
        try:
            self._feed_handler.shutdown_persist_writer()
        except Exception:
            logger.exception("close-request: feed writer shutdown failed")
        # SPEC-15 §5: app quit with the bridge up → disconnect in the shutdown
        # path. A clean teardown avoids a queued on_disconnect/on_error firing
        # into a destroying window (the poll thread is a daemon, but an
        # explicit stop is the spec contract). Lazy getattr: the bridge may be
        # unwired in tests/short-lived windows. stop_bridge() is idempotent.
        bridge = getattr(self, "_bridge_handler", None)
        if bridge is not None:
            try:
                bridge.stop_bridge()
            except Exception:
                logger.exception("close-request: bridge shutdown failed")
        pane = getattr(self, "_settings_pane", None)
        if pane is not None:
            try:
                pane.release()
            except Exception:
                logger.exception("close-request: settings release failed")
        # SPEC-68 §2.2: persist the seven UI-state keys. Advisory — a failed
        # save must never block the close, so the handler still returns False.
        self._save_ui_state_safely()
        return False  # allow default close handling

    def _build(self):
        """Composition root — all handler and view wiring lives here.

        This method is intentionally dense. It is the single place where
        all components are instantiated and connected. New handlers receive
        their dependencies here. See ARCHITECTURE.md §3.6 for the pattern.
        """
        # Chat render handler — owns text→bubble pipeline (Phase 2 refactor)
        self._wire_chat()
        left_panel = self._wire_projects()
        self._wire_agents(left_panel)
        self._wire_feed(left_panel)

    def _wire_chat(self):
        # Created here and injected into both MainContent and ChatHandler so neither
        # instantiates it directly. window.py is the composition root.
        from gi.repository import GLib
        from ui.handlers.chat_render_handler import ChatRenderHandler
        self._chat_render_handler = ChatRenderHandler(GLib_module=GLib)

        self._main_content = MainContent()
        # SPEC-09 SP3: lazy closure — AgentRuntimeHandler is built later
        # in _build; _on_stop_all_clicked resolves it inside the confirm
        # branch, never at wiring time.
        self._main_content.set_on_connect_clicked(self._on_connect_clicked)
        self._main_content.set_on_stop_all_clicked(lambda: self._on_stop_all_clicked())
        # SPEC-68 §2.5: branch popover + push confirm — both live here (the
        # composition root), the view only forwards clicks.
        self._main_content.set_on_branch_clicked(self._on_branch_clicked)
        self._main_content.set_on_push_clicked(self._on_push_clicked)
        # SPEC-68 §2.3 note: the file-tree and feed-handler Open callbacks
        # are wired LATER — the file tree in _wire_projects (the panel is
        # built there), the feed handler in _wire_feed (the handler is
        # built there). _wire_chat runs before both exist.
        # SPEC-15 SP2 BUG#6: the connect pip must be honest BEFORE any
        # click — 'unconfigured' when no bridge config exists, else
        # 'disconnected'.
        self._init_bridge_toolbar_state()

        # Session switch menu needs AgentManager — None in MVP (gateway strip:
        # handlers fall back to the local special-agent registry)
        self._main_content.set_agent_manager(None)
        self._main_content.set_chat_render_handler(self._chat_render_handler)
        self._chat_render_handler.set_main_content(self._main_content)

        # Chat handler — SPEC-05 R1: local runtime path only (no gateway arg).
        self._chat_handler = ChatHandler(
            main_content=self._main_content,
            agent_to_project=self._agent_to_project,
            projects_module=__import__("utils.projects", fromlist=["projects"]),
            GLib_module=GLib,
        )

        # Inject ChatRenderHandler into ChatHandler (window.py is composition root)
        self._chat_handler.set_chat_render_handler(self._chat_render_handler)

        # Wire Send button
        self._main_content.send_button.connect("clicked", self._chat_handler.on_send_clicked)

        # Fresh-launch Welcome splash tab — one-shot per session (see
        # MainContent.create_welcome_tab). Ordinary chat tab, closable via
        # the standard ×; once closed it stays closed for the session.
        self._main_content.create_welcome_tab()

    def _wire_projects(self):

        # Left panel — FileTreeHandler must be
        # built first: it is injected into LeftPanel, which wires sort/git-status
        # callbacks to it during __init__.
        file_tree_handler = FileTreeHandler()
        left_panel = LeftPanel(
            on_prompt_selected=self._on_prompt_selected,
            on_project_selected=None,  # SPEC-58 §2d: diff-viewer path deleted; double-click stays _toggle_drawer
            file_tree_handler=file_tree_handler,
        )
        self._file_tree_handler = file_tree_handler
        self._left_panel = left_panel
        self._left_panel.set_main_content(self._main_content)
        # SPEC-68 §2.3: file-tree activation → read-only source view. The
        # tree exists only now (_wire_chat ran before it did).
        left_panel._file_tree.set_on_open_source(self._on_open_source)

        return left_panel

    def _wire_agents(self, left_panel):
        # Agent card handler — agent_mgr stays None in MVP (no gateway agents;
        # AgentListHandler falls back to the local special-agent registry)
        from ui.handlers.agent_list_handler import AgentListHandler
        self._agent_list_handler = AgentListHandler(
            agent_mgr=None,
            on_agent_toggle=None,  # left_panel._on_agent_toggle_clicked handles membership directly
        )
        self._left_panel.set_agent_list_handler(self._agent_list_handler)

        # AgentRuntime handler — owns AgentRuntime instances for special agents (Phase 1.4)
        from ui.handlers.agent_runtime_handler import AgentRuntimeHandler
        self._agent_runtime_handler = AgentRuntimeHandler(
            main_content=self._main_content,
            chat_render_handler=self._chat_render_handler,
            GLib_module=GLib,
        )
        # Register built-in special agents from the registry
        # SPEC-12 (R3): the launch-time auto-open is GONE — agent tabs are not
        # created on boot; the Chat button opens the ACTIVE project's group
        # tab, and the private /ask view is a command path. No launch-time
        # project auto-open either (ProjectHandler._active_project_name starts
        # None — there is nothing to open at boot).
        from agent.special_agents import get_special_agents
        for agent_def in get_special_agents():
            self._agent_runtime_handler.add_special_agent(agent_def)

        # Inject into dependents after _agent_runtime_handler is assigned
        self._chat_handler.set_agent_runtime_handler(self._agent_runtime_handler)
        self._left_panel.set_special_agents(self._agent_runtime_handler)
        self._main_content.set_agent_runtime_handler(self._agent_runtime_handler)

        # SPEC-19 SP4 Part C: wire the live-bridge approver/resolver. MUST run
        # AFTER the ARH is constructed above — before this point in _build the
        # attribute is None (wiring it earlier crashed every launch with
        # AttributeError: 'NoneType' object has no attribute
        # 'request_live_bridge_approval').
        # Approver: a consequential page call → the EXISTING exec-approval card
        # (ARH.request_live_bridge_approval — same card machinery, same
        # _pending_approvals registry). Resolver: when the PM answers the card,
        # ARH.approve_exec calls back here → the surface resolves the page's
        # Promise. Setter-injection both ways; no cross-module imports.
        self._chat_render_handler.set_live_bridge_approver(
            self._agent_runtime_handler.request_live_bridge_approval)
        self._chat_render_handler.set_choice_send_fn(
            self._chat_handler.send_text_for_surface)
        self._agent_runtime_handler.set_live_bridge_resolver(
            self._resolve_live_bridge_call)

        # Agent builder handler — manages create/edit/delete for user-defined agents
        from ui.handlers.agent_builder_handler import AgentBuilderHandler
        self._agent_builder_handler = AgentBuilderHandler(
            GLib_module=GLib,
            parent_window=self,
            on_agent_saved=lambda name: self._agent_runtime_handler.reload_agents_and_mcp(
                on_complete=self._sync_special_agent_consumers
            ),
            on_agent_deleted=lambda name: self._agent_runtime_handler.reload_agents_and_mcp(
                on_complete=self._sync_special_agent_consumers
            ),
        )

        # Wire left panel agent builder callbacks. Create (card click) and
        # edit (row double-click) both open the SAME slide-down drawer, which
        # the left panel parents into the row's own container (file-tree
        # drawer shape) — NOT into the chat pane.
        self._left_panel.set_on_create_agent(lambda: self._open_agent_builder())
        self._left_panel.set_on_edit_agent(lambda name: self._open_agent_builder(name))
        self._left_panel.set_on_delete_agent(lambda name: self._agent_builder_handler.delete_agent_with_confirmation(name))
        self._left_panel.set_agent_drawer_factory(self._build_agent_form)

        # Settings handler — manages provider list, save/delete/test operations
        from ui.handlers.settings_handler import SettingsHandler
        self._settings_handler = SettingsHandler(
            GLib_module=GLib,
            parent_window=self,
            on_providers_changed=None,  # wired via wire_settings_handler below
            on_status_changed=None,
        )

        # Settings pane lives in the left notebook for the life of the window.
        from ui.handlers.telegram_settings_controller import TelegramSettingsController
        from ui.views.settings_dialog import SettingsDialog
        from ui.wiring import wire_settings_handler
        self._telegram_settings = TelegramSettingsController(GLib_module=GLib)
        self._settings_pane = SettingsDialog(
            parent=self,
            handler=self._settings_handler,
            telegram_controller=self._telegram_settings,
        )
        self._left_panel.set_settings_pane(self._settings_pane.widget())
        self._left_panel.set_on_settings_hidden(self._settings_pane.release)
        self._settings_handler = wire_settings_handler(
            self._settings_handler,
            self._left_panel,
            settings_dialog_factory=lambda: self._settings_pane,
            agent_builder_factory=lambda: getattr(
                self._left_panel, "agent_drawer_widget", None
            ),
            on_runtimes_refresh=self._on_providers_changed,  # SPEC-01
        )

        # Prompts handler — wired to left_panel after both are created
        from ui.handlers.prompts_handler import PromptsHandler
        self._prompts_handler = PromptsHandler(
            on_refresh_ui=lambda: self._left_panel.refresh_prompts(),
            on_prompt_loaded=lambda fp, name, content: self._on_prompt_selected(content),
        )
        self._left_panel.set_prompts_handler(self._prompts_handler)

        # Activity handler — owns the activity-pill state machine (Phase 6).
        # UI-PILLBAR P1: the resolver targets the SHARED pill in the project
        # bar (main_content.activity_pill()) — one stable widget on every
        # tab. The adapter's catch-up machinery no-ops (surface identity
        # never changes); it stays as the duck-type the handler speaks.
        self._activity_handler = ActivityHandler(
            status_target=ActivityPillAdapter(
                lambda: (
                    self._main_content.activity_pill()
                    if getattr(self, "_main_content", None) is not None
                    else None
                )
            ),
            main_content=self._main_content,
            GLib_module=GLib,
        )
        # Wire AgentRoutingTable so _is_ui_active can resolve project tabs for agent keys
        self._activity_handler.set_agent_routing(self._agent_to_project)

        # Media handler — owns STT (OpenRouter cloud push-to-talk) + improve (Phase 4)
        self._media_handler = MediaHandler(
            main_content=self._main_content,
            improve_module=__import__("utils.improve", fromlist=["improve"]),
            GLib_module=GLib,
        )

        # Clip-paste handler — SPEC-70: Ctrl+V image paste into the input.
        # Refusal nudges surface as System bubbles on the CURRENT tab
        # (mirrors _show_feed_send_error); the handler itself never renders.
        def _clip_paste_nudge(text):
            try:
                if self._chat_render_handler is None:
                    return
                session_key = self._main_content.get_current_session_key()
                self._chat_render_handler.render_sync("System", text, session_key)
            except Exception:
                logger.exception("[clip-paste] Could not surface the paste nudge")

        self._clip_paste_handler = ClipPasteHandler(
            main_content=self._main_content,
            GLib_module=GLib,
            Gdk_module=Gdk,
            Gtk_module=Gtk,
            nudge_fn=_clip_paste_nudge,
        )
        self._clip_paste_handler.attach(self._main_content.user_input)

        # Input toolbar handler — owns find/replace, spell check, file I/O (Phase 5)
        from ui.handlers.input_toolbar_handler import InputToolbarHandler
        self._input_toolbar_handler = InputToolbarHandler(
            main_content=self._main_content,
            GLib_module=GLib,
        )

        # Wire input toolbar callbacks to handler — verified against actual setter names
        # NOTE: uses 'input_toolbar' to avoid shadowing the app-level 'toolbar' variable
        input_toolbar = self._main_content.toolbar
        input_toolbar.set_on_spell_toggle(self._input_toolbar_handler.toggle_spell_check)
        input_toolbar.set_on_open_file(self._input_toolbar_handler.load_file)
        input_toolbar.set_on_save_file(self._input_toolbar_handler.save_to_file)
        input_toolbar.set_on_find(self._input_toolbar_handler.find)
        input_toolbar.set_on_find_next(self._input_toolbar_handler.find_next)
        input_toolbar.set_on_find_prev(self._input_toolbar_handler.find_prev)
        input_toolbar.set_on_replace(self._input_toolbar_handler.replace_current)
        input_toolbar.set_on_replace_all(self._input_toolbar_handler.replace_all)
        input_toolbar.set_on_select_all(self._on_select_all)
        # Wire input buffer's 'changed' signal to handler + count update.
        # The previous set_on_buffer_changed(...) was a no-op storage call
        # (chat_input_toolbar.set_on_buffer_changed just stores the cb).
        # Real wiring: main_content exposes its own buffer-changed signal
        # (added in Phase 8), and we bridge it to (a) handler.on_buffer_changed
        # for spell-check debounce and (b) toolbar.update_word_count for the
        # user-visible word/char count label.
        def _on_input_buffer_changed(_buf):
            self._input_toolbar_handler.on_buffer_changed()
            words, chars, tokens = self._input_toolbar_handler.compute_count()
            self._main_content.toolbar.update_word_count(words, chars, tokens)

        self._main_content.set_on_buffer_changed(_on_input_buffer_changed)

        # Right-click spell-check suggestions on the input TextView.
        # Uses Gtk.TextView.set_extra_menu() — the GTK4-native context menu.
        # The TextView handles showing the menu; we just populate it.
        # This avoids the GestureClick grab conflicts with manual popovers
        # that caused UI freezes on Wayland.
        def _on_input_right_click(n_press, x, y, menu: Gio.Menu, action_group: Gio.SimpleActionGroup):
            """Right-click on input TextView — populate extra menu with spell suggestions."""
            handler = self._input_toolbar_handler
            if not handler.is_spell_enabled():
                return
            text_view = self._main_content.user_input
            # Move cursor to click position so the menu appears in context
            result, iter_at_pos = text_view.get_iter_at_location(int(x), int(y))
            if not result:
                return
            # Check if the iter has the spell-error tag
            buf = text_view.get_buffer()
            tag_table = buf.get_tag_table()
            spell_tag = tag_table.lookup("spell-error")
            if spell_tag is None:
                return  # spell check never ran (no tag created yet)
            if not iter_at_pos.has_tag(spell_tag):
                return  # word is not misspelled — no suggestions
            # Fetch suggestions
            suggestions = handler.get_suggestions_at_iter(iter_at_pos)
            # STALE-1 fix: capture clicked word text for later verification
            clicked_word = handler.get_word_at_iter(iter_at_pos)
            offset = iter_at_pos.get_offset()

            # Build suggestion menu items with Gio actions
            suggestion_section = Gio.Menu()
            if not suggestions:
                suggestion_section.append("(no suggestions)", None)
            else:
                for i, suggestion in enumerate(suggestions):
                    action_name = f"suggest_{i}"
                    # Create a parameterless action for this suggestion
                    def _make_apply(sugg=suggestion, off=offset, word=clicked_word):
                        def _apply(_action, _param):
                            fresh_iter = buf.get_iter_at_offset(off)
                            if not fresh_iter.inside_word():
                                logger.warning(
                                    "spell-suggestion: clicked word no longer at offset %d; ignoring",
                                    off,
                                )
                                return
                            current_word = handler.get_word_at_iter(fresh_iter)
                            if current_word.lower() != word.lower():
                                logger.warning(
                                    "spell-suggestion: word at offset %d changed from %r to %r; ignoring",
                                    off, word, current_word,
                                )
                                return
                            handler.replace_word_at_iter(fresh_iter, sugg)
                        return _apply
                    action = Gio.SimpleAction.new(action_name, None)
                    action.connect("activate", _make_apply())
                    action_group.add_action(action)
                    suggestion_section.append(suggestion, f"spell.{action_name}")
            menu.append_section(None, suggestion_section)

        self._main_content.set_on_input_right_click(_on_input_right_click)

        # Project handler — owns active project state + agent-to-project routing (Phase 3)
        from ui.handlers.project_handler import ProjectHandler
        self._projects = __import__("utils.projects", fromlist=["projects"])
        self._awareness = __import__("utils.project_awareness", fromlist=["project_awareness"])
        self._project_handler = ProjectHandler(
            left_panel=self._left_panel,
            projects_module=self._projects,
            agent_to_project=self._agent_to_project,  # shared AgentRoutingTable — ProjectHandler writes, ChatHandler reads
            GLib_module=GLib,
            awareness_module=self._awareness,
        )
        # Revert-failure toast → project chat (the surface the review flow used).
        self._project_handler.set_on_revert_status(self._on_command_text)
        # Wire left_panel project events → ProjectHandler
        # Project list handler — provides project cards with colors and data
        from ui.handlers.project_list_handler import ProjectListHandler
        self._project_list_handler = ProjectListHandler(
            on_project_opened=self._project_handler.open_project,
        )
        left_panel._file_tree.set_project_list_handler(self._project_list_handler)
        left_panel._file_tree.set_on_navigate_back(self._on_file_tree_navigate_back)
        left_panel._file_tree.set_on_project_opened(self._project_handler.open_project)
        left_panel._file_tree.set_on_create_project(
            lambda name: self._project_handler.create_project(name, pm_name="Captain", pm_id="cli")
        )
        left_panel._file_tree.set_project_handler(self._project_handler)
        self._main_content.set_file_tree(self._left_panel._file_tree)
        self._left_panel.set_toggle_agent_callback(self._project_handler.toggle_agent)

        # Wire MainContent → ProjectHandler (for right-click project tab menu)
        self._main_content.set_project_handler(self._project_handler)
        # SPEC-39 §2.5: reply witness needs project members without a
        # ProjectHandler import inside the runtime handler.
        if self._agent_runtime_handler is not None and hasattr(
            self._agent_runtime_handler, "set_on_room_members"
        ):
            self._agent_runtime_handler.set_on_room_members(
                self._project_handler.get_project_members
            )
        self._main_content.set_on_project_tab_closed(
            lambda name: self._close_project_tab(name)
        )
        self._chat_handler.set_project_handler(self._project_handler)

        # Wire feed bar — updates when project opens or members change
        self._main_content.set_on_project_settings_update(self._on_feed_bar_update)
        # SPEC-68 §2.3: the FeedHandler is built in _wire_feed (after this
        # point), so its Open→source-view callback is late-bound there.

        # SPEC-52: timer boot sweep runs when a project is opened (not at
        # window boot — the PM opens projects). _project_handler exists here,
        # so registering the hook now is safe.
        self._project_handler.set_on_project_opened(self._boot_sweep_timers)


    def _wire_feed(self, left_panel):
        # ── Feed handler + feed tab (Phase 2) ────────────────────────────────
        # ── Feed handler + feed tab (Phase 2 — Project Feed) ─────────────────────
        #
        # Architecture: LeftPanel Projects tab owns the FeedTab view (created once).
        # FeedHandler manages card state. FeedHandler is told about FeedTab via set_feed_tab().
        # window wires project lifecycle → LeftPanel ↔ FeedHandler coordination.
        #
        # Order: FeedHandler → CrabWatch → FeedTab → wire callbacks

        from ui.handlers.feed_handler import FeedHandler

        def _on_send_to_agent(session_key: str, text: str):
            """Send a message to an agent tab (used for rejection notifications)."""
            # SPEC-05 R1: live — FeedHandler's on_send_to_agent ctor arg.
            # SPEC-58 r4 chunk 2: the _get_runtime guard can raise
            # (RuntimeError "No provider configured — ..." / "No API key
            # configured for provider ..."); never let it kill the Feed
            # callback — warn and surface in the visible tab.
            try:
                self._agent_runtime_handler.send_to_special_agent(session_key, text)
            except Exception as exc:
                logger.warning(
                    "[feed-send] Rejection notify failed for %r: %s",
                    session_key, exc)
                self._show_feed_send_error(session_key, exc)

        # NOTE: the former _on_show_feed_subtab closure was deleted with the
        # B.2 feed-interception block — feeding the registry's tab-switch
        # callback was its only consumer (dead since SP4). SPEC-45: cards are
        # posted by the feed_card tool, so no interception exists at all.
        # (The text-extraction mechanism it belonged to is deleted.)

        # FeedHandler created before FeedTab — set_feed_tab() called after FeedTab exists
        self._feed_handler = FeedHandler(
            GLib=GLib,
            on_send_to_agent=_on_send_to_agent,
            get_chat_box_for_session=self._main_content.get_chat_box_for_session,
            on_approve_exec=self._agent_runtime_handler.approve_exec,  # Phase E
            # FIX 8 (SPEC-05 SP2 audit): git-reject member fan-out needs
            # get_project_members. Safe as ctor arg: ProjectHandler is built
            # at :387, BEFORE this site (:441).
            project_handler=self._project_handler,
        )
        # SPEC-68 §2.3: feed Open action → read-only source view.
        self._feed_handler.set_on_open_source(self._on_feed_open_source)

        # CrabWatch — filesystem watcher for project feed
        from ui.handlers.crabwatch_handler import CrabWatchHandler
        self._crabwatch_handler = CrabWatchHandler(
            GLib_module=GLib,
            on_event=self._feed_handler.on_filesystem_event,
        )

        # Telegram bridge handler (SPEC-15 SP2 part D). Constructed once here,
        # like every other handler. The ARH reference is setter-injected
        # (house pattern — this module never imports ARH, preserving handler
        # isolation). State signals marshal to the main thread via GLib.idle_add;
        # the toolbar + error feed cards are driven by them.
        from ui.handlers.telegram_bridge_handler import TelegramBridgeHandler
        self._bridge_handler = TelegramBridgeHandler(
            dispatch=GLib.idle_add,
            on_state_change=self._on_bridge_state_change,
            on_feed_card=self._emit_bridge_notice_card,
        )
        self._bridge_handler.set_agent_runtime_handler(self._agent_runtime_handler)
        # SPEC-15 SP3a: bridge needs the FeedHandler to re-read approval cards
        # after approve_exec (setter-injected; no handler-import).
        self._bridge_handler.set_feed_handler(self._feed_handler)
        # SPEC-15 SP4: remote stop-all + /status — injected callbacks so the
        # bridge never imports window/ARH (handler isolation). The stop-all
        # action reuses the real halt path WITHOUT the GTK confirm dialog.
        self._bridge_handler.set_stop_all_handler(self._remote_stop_all)
        self._bridge_handler.set_status_provider(self._remote_status_summary)
        self._emit_startup_check_card()

        # FeedTab created here (once) — inject into LeftPanel's Projects "Feed" sub-tab
        from ui.views.feed_tab import FeedTab
        self._feed_tab = FeedTab()

        # Tell FeedHandler about the FeedTab (FeedHandler needs it to add/remove cards)
        self._feed_handler.set_feed_tab(self._feed_tab)

        # CanvasesTab (SPEC-72): third Projects sub-tab; window owns
        # open/delete, resolving the path at click time.
        from ui.views.canvases_tab import CanvasesTab
        self._canvases_tab = CanvasesTab()
        self._canvases_tab.set_on_canvas_action(self._on_canvas_action)
        self._canvases_tab.attach_html_surface()
        self._left_panel.set_canvases_tab(self._canvases_tab)

        # Phase 5 + Phase 6: wire auto-accept warning dialog callback.
        # Phase 6: signature expanded to (category, agent_name, on_confirm,
        # on_cancel) per SPEC-AUTO-ACCEPT-GRANULAR-1 §2.6 BUG #6 fix. The
        # legacy 3-arg form is still honored by FeedHandler.set_show_auto_accept_warning
        # (legacy wrapper _on_auto_accept_toggled) but no longer wired here.
        self._feed_handler.set_show_auto_accept_warning(
            lambda category, agent_name, on_confirm, on_cancel: self._show_auto_accept_warning_v2(
                category, agent_name, on_confirm, on_cancel
            )
        )

        # V2: wire exec auto-accept callback (Phase 6 / §2.5 + §2.6).
        # FeedHandler.set_check_exec_auto_accept_callback_for_handler() takes
        # ARTH's setter and connects it to FH's getter, breaking the import
        # cycle (§8.6 R2 no handler-to-handler imports). When ARTH's
        # _do_approval_needed runs, it queries FH.get_exec_auto_accept_mode()
        # to decide whether to bypass card creation in Silent mode.
        self._feed_handler.set_check_exec_auto_accept_callback_for_handler(
            self._agent_runtime_handler.set_check_exec_auto_accept_callback
        )

        # Populate agent scope dropdown with registered agent names.
        self._feed_handler.set_agent_options_for_dropdown()

        # ── Project settings bar — wire all callbacks (SPEC-...-FIX-3 §2.2) ──
        # Round 2 BUG #4: main_content clicks → window handlers.
        # Settings live on the left-notebook Settings tab. The project bar
        # has no gear.
        self._main_content.set_on_agent_cycle(self._on_agent_cycle_clicked)
        self._main_content.set_on_autoaccept_cycle(self._on_autoaccept_cycle_clicked)

        # Round 2 BUG #4: wire ProjectHandler solo-change -> bar refresh.
        self._project_handler.set_on_solo_target_changed(self._on_solo_target_changed)

        # Round 3 BUG #1/#2: register NAMED lifecycle methods as additional
        # callbacks (project_handler supports multiple open/close callbacks).
        self._project_handler.set_on_project_opened(self._on_project_opened)
        self._project_handler.set_on_project_closed(self._on_project_closed)
        # SOR §2.7: project-created System bubble (composition-root side).
        # Named handler renders the "add Supervisor manually" instruction into
        # the new project's chat tab. Create-only — never fires for open_project.
        self._project_handler.set_on_project_created(self._on_project_created_system_bubble)

        # Round 3 BUG #4: after async auto-accept confirmation, refresh the bar.
        self._feed_handler.set_on_auto_accept_level_changed(
            self._on_auto_accept_level_changed
        )

        # Inject FeedTab into LeftPanel's Projects notebook "Feed" sub-tab
        self._left_panel.set_feed_tab(self._feed_tab)

        # SPEC-06 SP5c-2 B.2: the ChatRenderHandler → FeedHandler
        # interception wiring was deleted here (dead since SP4 — CRH stored
        # the callback but never invoked it). SPEC-45 removed the text
        # extraction that remained: cards come from the feed_card tool.
        self._chat_render_handler.set_project_name("")  # set per-project when project opens

        # ── Wire project lifecycle → FeedHandler + CrabWatch ──────────────────────────
        #
        # When project OPENS:
        #   1. FeedHandler loads feed.json for the project
        #   2. CrabWatch starts watching the project directory
        #   3. ChatRenderHandler gets the project name for render context
        #   4. Feed bar is updated
        #
        # When project CLOSES:
        #   1. FeedHandler clears its state for the project
        #   2. CrabWatch stops watching
        #   3. Feed bar is cleared

        self._project_handler.set_on_project_opened(
            lambda n, p: (
                self._main_content.create_chat_tab(f"project:{n}", f"Project: {n}"),
                self._left_panel.open_project_view(self._feed_tab, self._canvases_tab),
                self._feed_handler.on_project_opened(n, p),
                self._crabwatch_handler.start_watching(p, n),
                self._chat_render_handler.set_project_name(n),
                self._agent_runtime_handler.set_active_project(n, p),
                # SPEC-AGENT-DASHBOARD: rebuild the dashboard rows for the
                # newly opened project (was: clear the event drawer).
                self._refresh_agent_dashboard(),
                self._on_feed_bar_update(n, len(self._project_handler.get_project_members(n)) if n else 0),
                # LOW-7 wiring: publish the active project path so the
                # path-sandbox policy in utils/image_paths.py (read by
                # render/html.py and utils/live_reader.py for image blocks)
                # scopes to the project root (in addition to the home + /tmp
                # fallbacks). Helper lives in ui/wiring.py so it's testable
                # in isolation.
                set_active_project_path(p),
                # PHASE-5: seed per-project prompts, wire handlers, refresh UI
                # (SPEC-PROJECT-PROMPTS-DIRECTORY §2.4 — lazy-seed on open,
                # reset to app fallback on close; appended last so a failure
                # here can never skip pre-existing lifecycle cleanup above)
                seed_project_prompts(p),
                self._prompts_handler.set_project_path(p),
                self._input_toolbar_handler.set_project_path(p),
                self._prompts_handler.load_prompts(),
                self._left_panel.refresh_prompts(),
                # SPEC-72: canvases list for the opened project (appended
                # last — a failure here never skips cleanup above).
                self._canvases_tab.on_project_opened(n, p),
            )
        )
        self._project_handler.set_on_project_closed(
            lambda name: (
                self._feed_handler.on_project_closed(name),
                self._crabwatch_handler.stop_watching(),
                self._chat_render_handler.set_project_name(""),
                self._agent_runtime_handler.clear_active_project(),
                self._on_feed_bar_update(None, 0),
                # SPEC-AGENT-DASHBOARD §7 ("no project open"): with the active
                # project cleared, the refresh falls back to list(registered)
                # instead of leaving the closed project's members on screen.
                self._refresh_agent_dashboard(),
                # LOW-7 wiring: clear the env var when no project is active so
                # the viewer falls back to home + /tmp only.
                clear_active_project_path(),
                # PHASE-5: reset handlers to app-level fallback and refresh UI
                # (SPEC-PROJECT-PROMPTS-DIRECTORY §2.4)
                self._prompts_handler.set_project_path(None),
                self._input_toolbar_handler.set_project_path(None),
                self._prompts_handler.load_prompts(),
                self._left_panel.refresh_prompts(),
                # SPEC-UI-RESPONSIVENESS-2 Phase 1: flush the background feed
                # writer on project close (appended last so a failure here can
                # never skip the pre-existing lifecycle cleanup above).
                self._feed_handler.shutdown_persist_writer(),
                # SPEC-72: clear the canvases list (appended last).
                self._canvases_tab.on_project_closed(name),
            )
        )
        # SPEC-AGENT-DASHBOARD §2.3: COMPOSE the members-changed callback —
        # the feed-bar count update AND the dashboard refresh both run. Do not
        # replace _on_feed_bar_update; a removed agent disappears from the
        # dashboard and an added one appears with an em dash.
        self._project_handler.set_on_members_changed(
            lambda n, m: (
                self._on_feed_bar_update(n, len(m)),
                self._refresh_agent_dashboard(),
            )
        )
        # ── End Feed handler ──────────────────────────────────────────────
        # Collab handler — collaboration commands (Phase 7)
        self._collab_handler = CollabHandler()
        # Session handler — session switching (Phase 7)
        # Needs AgentManager and ProjectHandler injected via setters after connect
        self._session_handler = SessionHandler(
            agent_manager=None,   # stays None in MVP (gateway strip; local agents only)
            project_handler=self._project_handler,
        )

        # Command handler — owns backtick command parsing + routing (Phase 0.2)
        # Created AFTER ProjectHandler is initialized.
        from ui.handlers.command_handler import CommandHandler
        self._command_handler = CommandHandler(
            agent_manager=None,    # stays None in MVP (gateway strip; local agents only)
            project_handler=self._project_handler,
            GLib_module=GLib,
            # SPEC-58 §2c: response_card is never built into a widget (the
            # Pango card pipeline is gone). The on_display_card slot stays so
            # the ctor signature does not grow a required argument; the
            # callback ignores the dict.
            on_display_card=lambda card: None,
            on_display_text=self._on_command_text,
            collab_handler=self._collab_handler,
            session_handler=self._session_handler,
        )
        self._command_handler.set_prefix(COMMAND_PREFIX)   # BUG #9 fix: read prefix from config
        # Inject CommandHandler into ChatHandler (ChatHandler calls process_input before send)
        self._chat_handler.set_command_handler(self._command_handler)
        # Populate CommandHandler with special agent names for @mention resolution in ask/stop commands
        self._command_handler.set_special_agents(self._agent_runtime_handler.get_special_agents())
        # Wire FeedHandler into AgentRuntimeHandler (Phase D: tool call feed cards)
        self._agent_runtime_handler.set_feed_handler(self._feed_handler)
        # SPEC-66 §2.8: /stop wiring. Both the chat input and the agent-response
        # command loop reach the runtime through these seams (handlers never
        # import each other). Idle /stop is a no-op message in cancel_agent.
        # NOTE: _agent_command_handler does not exist yet here — it is built
        # later in _build (Phase 6.2 block). Its /stop seam is wired there,
        # right after construction.
        self._chat_handler.set_on_cancel_session(
            self._agent_runtime_handler.cancel_agent
        )
        # Wire AgentRoutingTable into AgentRuntimeHandler (solo DM response routing)
        self._agent_runtime_handler.set_agent_routing(self._agent_to_project)
        # Wire ProjectHandler → AgentRuntimeHandler for /clear command.
        # Spec: docs/specs/STEP-COUNT-RESET-FIX.md Edit 5. The /clear command
        # resets a special agent's in-memory conversation + deletes the
        # persisted JSON so step_count starts fresh.
        self._project_handler.set_clear_callback(self._agent_runtime_handler.clear_conversation)
        # Wire the /clear UI side effect: empty the chat box after the
        # data-plane clear succeeds. Handoff: clear-ui-fix.md. The closure
        # resolves the chat box via _main_content.get_chat_box_for_session
        # and removes all its children. Runs on the main thread (cmd_clear
        # is dispatched via CommandHandler which is on the main thread
        # when called from the chat input).
        self._project_handler.set_clear_chat_callback(
            lambda sk: self._clear_chat_box(sk)
        )
        # Wire local agent lifecycle → ActivityHandler (offline mode progress bar)
        # SPEC-AGENT-DASHBOARD §2.3: COMPOSE both lifecycle callbacks — the
        # activity pill still updates AND the dashboard refreshes so the row's
        # state label and Clear sensitivity follow is_loop_active.
        self._agent_runtime_handler.set_on_agent_start(
            lambda sk: (
                self._activity_handler.on_agent_start(sk),
                self._refresh_agent_dashboard(),
            )
        )
        self._agent_runtime_handler.set_on_agent_end(
            lambda sk: (
                self._activity_handler.on_agent_end(sk),
                self._refresh_agent_dashboard(),
            )
        )
        # SPEC-16 SP2: local text slices and tool starts drive the pill.
        # on_chat_delta(delta_text, session_key); on_tool_use(tool_name, session_key).
        self._agent_runtime_handler.set_on_stream_delta(
            lambda sk, delta: self._activity_handler.on_chat_delta(delta, sk)
        )
        self._agent_runtime_handler.set_on_tool_start(
            lambda sk, name: self._activity_handler.on_tool_use(name, sk)
        )

        # Phase A — Wire the context-meter callback via the
        # set_on_token_breakdown_extra() slot. The existing
        # _on_token_breakdown in agent_runtime_handler.py dispatches to
        # the logger.info (preserved) and to this extra listener.
        def _on_context_meter(sk: str, breakdown: dict) -> None:
            # SPEC-AGENT-DASHBOARD §2.3: every breakdown refreshes the agent
            # dashboard rows. The button-bar context meter was removed, so no
            # per-tab meter painting happens here.
            self._refresh_agent_dashboard()
        self._agent_runtime_handler.set_on_token_breakdown_extra(_on_context_meter)

        # Phase B — Wire /compact data-plane + UI side-effect.
        self._project_handler.set_compact_callback(
            self._agent_runtime_handler.compact_conversation
        )
        self._project_handler.set_compact_chat_callback(
            lambda sk, result: self._show_compact_bubble(sk, result)
        )
        self._wire_group_tool_callbacks()

        # ── Agent Command Handler (Phase 6.2) ─────────────────────────────────────
        # Scans agent responses for backtick commands, routes to target agents,
        # and relays answers back to the asking agent via pending-ask tracking.
        from ui.handlers.agent_command_handler import AgentCommandHandler
        self._agent_command_handler = AgentCommandHandler(GLib_module=GLib)
        self._agent_command_handler.set_command_handler(self._command_handler)
        self._agent_command_handler.set_agent_runtime_handler(self._agent_runtime_handler)
        # SPEC-66 §2.8: the agent-response command loop's /stop seam — wired
        # here (right after construction), NOT in _wire_feed where the handler
        # does not exist yet (that ordering was a launch crash).
        self._agent_command_handler.set_on_cancel_session(
            self._agent_runtime_handler.cancel_agent
        )
        # Wire callbacks into both agent response pipelines
        self._chat_handler.set_on_agent_response(self._agent_command_handler.on_agent_response)
        # SPEC-15 SP3b: COMPOSE the ARH's single response slot — keep the
        # agent-command parsing AND mirror Supervisor replies to the phone.
        # (The slot is not stolen; _on_agent_response calls both.)
        self._agent_runtime_handler.set_on_agent_response(self._on_agent_response)
        self._agent_runtime_handler.set_on_agent_error(self._agent_command_handler.on_agent_error)

        # SPEC-AGENT-DASHBOARD: construct the AgentDashboard in the same early
        # slot the event drawer used to occupy. The dashboard widget is a
        # lightweight Gtk.Box shell; the actual re-parenting of main_content
        # into the vertical Paned happens in the paned block at the end of
        # _build(). The old event drawer shell and its wiring handler are no
        # longer mounted — that wiring must not run; it appends to a drawer.
        self._agent_dashboard = AgentDashboard()
        self._agent_dashboard.set_on_compact(self._on_dashboard_compact)
        self._agent_dashboard.set_on_clear(self._on_dashboard_clear)
        # SPEC-AGENT-DASHBOARD §6: populate immediately so a fresh app with no
        # open project already shows every registered local agent in the header
        # summary (not a blank "No agents" until the first event/project open).
        self._refresh_agent_dashboard()

        # Wire STT + improve buttons
        self._main_content.set_on_stt_click(self._media_handler.on_stt_click)
        self._main_content.set_on_improve_click(self._media_handler.on_improve_click)

        # Right-side vertical stack: main content fills the pane
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right_box.append(self._main_content)

        # Horizontal paned split: left panel | right content
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_start_child(left_panel)
        paned.set_end_child(right_box)
        paned.set_resize_start_child(True)
        paned.set_resize_end_child(True)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)
        paned.set_position(250)
        # SPEC-68 §2.2: promoted from a local so MainWindow._apply_ui_state()
        # can restore the saved left/right split.
        self._h_paned = paned

        # Vertical layout: the paned is the only child (SPEC-58 §2e — the
        # A-9 status bar and its agent_id label are gone).
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.append(paned)

        self.set_child(main_box)

        # ── Agent Dashboard (SPEC-AGENT-DASHBOARD) ───────────────────────
        # Wrap main_content in a vertical Paned with the dashboard below.
        # The dashboard is global (one per window), not per-tab.
        # NOTE: self._agent_dashboard is constructed earlier in _build();
        # this block only handles the re-parenting of main_content into the Paned.
        # Position, shrink and resize flags are unchanged from the drawer shell.
        self._activity_paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self._activity_paned.set_end_child(self._agent_dashboard)
        # Default: most space to chat (chat ~600px of ~800px window)
        self._activity_paned.set_position(600)
        self._activity_paned.set_shrink_end_child(True)
        self._activity_paned.set_resize_end_child(False)
        # Remove main_content from right_box BEFORE re-parenting it into the
        # new vertical Paned (GTK4 paned asserts child is unparented).
        right_box.remove(self._main_content)
        self._activity_paned.set_start_child(self._main_content)
        right_box.append(self._activity_paned)

        # SPEC-68 §2.2: last step of the composition root — apply persisted
        # geometry, the left notebook page, the last project, and the solo
        # target. Advisory only: a bad file never blocks startup.
        self._apply_ui_state()

    # ── UI state (SPEC-68 §2.2) ──────────────────────────────────────────────

    def _gather_ui_state(self) -> dict:
        """Collect the seven persisted keys from the live widgets.

        ONE helper for both writers (close-request and the solo-target
        callback), so the two can never drift apart. A value that cannot be
        read is simply omitted: get_width()/get_height() return 0 before the
        window is realized and a 0 would clamp to the range floor, which would
        silently shrink the next launch (SPEC-68 §7 keeps the previous ints).
        """
        state: dict = {}
        width = self.get_width()
        height = self.get_height()
        if not width or not height:
            # 0 means "not realized yet" (the startup project-open save runs
            # before the surface exists). Carry the persisted ints forward so
            # this write does not erase them — SPEC-68 §7 "previous ints kept".
            try:
                prior = load_ui_state()
            except Exception:
                logger.exception("ui-state: prior geometry read failed")
                prior = {}
            width = width or prior.get("width")
            height = height or prior.get("height")
        if width:
            state["width"] = width
        if height:
            state["height"] = height

        h_paned = getattr(self, "_h_paned", None)
        if h_paned is not None:
            state["h_pane"] = h_paned.get_position()
        activity_paned = getattr(self, "_activity_paned", None)
        if activity_paned is not None:
            state["v_pane"] = activity_paned.get_position()
        main_content = getattr(self, "_main_content", None)
        chat_paned = getattr(main_content, "_chat_paned", None) if main_content else None
        if chat_paned is not None:
            state["chat_pane"] = chat_paned.get_position()

        left_panel = getattr(self, "_left_panel", None)
        notebook = getattr(left_panel, "_PAP_notebook", None) if left_panel else None
        if notebook is not None:
            state["left_page"] = notebook.get_current_page()

        project_handler = getattr(self, "_project_handler", None)
        if project_handler is not None:
            name = project_handler.get_active_project_name()
            path = project_handler.get_active_project_path()
            if name:
                state["last_project_name"] = name
            if path:
                state["last_project_path"] = path
            # dict[str, str | None] → None values omitted (a project with no
            # solo target is an absent key, not an empty string).
            solo = {
                k: v for k, v in dict(project_handler._solo_targets).items()
                if isinstance(v, str) and v
            }
            if solo:
                state["solo_targets"] = solo
        return state

    def _save_ui_state_safely(self) -> None:
        """Gather and persist UI state. Never raises — state is advisory."""
        try:
            save_ui_state(self._gather_ui_state())
        except Exception:
            logger.exception("ui-state: save failed (state is advisory)")

    def _apply_ui_state(self) -> None:
        """Apply persisted UI state after all widgets exist (SPEC-68 §2.2).

        Order matters: geometry first, then the left page, then the project
        (whose opened-callback re-saves state), then the solo target — which
        can only be restored once the project's members are known.
        """
        try:
            state = load_ui_state()
        except Exception:
            logger.exception("ui-state: load failed (starting with defaults)")
            return
        if not state:
            return

        width = state.get("width")
        height = state.get("height")
        if width is not None and height is not None:
            self.set_default_size(width, height)

        h_paned = getattr(self, "_h_paned", None)
        if h_paned is not None and state.get("h_pane") is not None:
            h_paned.set_position(state["h_pane"])
        activity_paned = getattr(self, "_activity_paned", None)
        if activity_paned is not None and state.get("v_pane") is not None:
            activity_paned.set_position(state["v_pane"])
        main_content = getattr(self, "_main_content", None)
        chat_paned = getattr(main_content, "_chat_paned", None) if main_content else None
        if chat_paned is not None and state.get("chat_pane") is not None:
            chat_paned.set_position(state["chat_pane"])

        left_page = state.get("left_page")
        left_panel = getattr(self, "_left_panel", None)
        notebook = getattr(left_panel, "_PAP_notebook", None) if left_panel else None
        if notebook is not None and left_page is not None:
            notebook.set_current_page(left_page)

        name = state.get("last_project_name")
        path = state.get("last_project_path")
        project_handler = getattr(self, "_project_handler", None)
        if not path or not os.path.isdir(path) or project_handler is None:
            return
        project_name = name or os.path.basename(path.rstrip(os.sep))
        try:
            project_handler.open_project(project_name, path)
        except Exception:
            logger.exception("ui-state: restoring project %r failed", path)
            return

        # Solo target: only when that session is still a member of the
        # project (a removed agent must not leave the room pointed at a ghost).
        target = (state.get("solo_targets") or {}).get(project_name)
        if not target:
            return
        try:
            members = project_handler.get_project_members(project_name) or []
            if target in members:
                project_handler.set_solo_target(project_name, target)
        except Exception:
            logger.exception("ui-state: restoring solo target %r failed", target)


    # ── Keyboard shortcuts ───────────────────────────────────────────────────

    def _set_window_icon(self):
        """Set the window icon from the PNG icon set (GTK4 via GdkSurface approach)."""
        from pathlib import Path
        icon_path = str(Path(__file__).resolve().parent.parent / "icons" / "256.png")
        surface = self.get_surface()
        if surface is None:
            return
        try:
            texture = Gdk.Texture.new_from_filename(icon_path)
            surface.set_icon_list([texture])
        except Exception as e:
            logger.warning(f"Could not load window icon: {e}")

    def _on_realize(self, widget):
        """Called when the widget surface is created. Set the window icon here."""
        self._set_window_icon()

    def _setup_keyboard_shortcuts(self):
        """Bind Shift+Enter in the input box to send."""
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_input_key_press)
        self._main_content.user_input.add_controller(controller)

    def _on_input_key_press(self, controller, keyval, keycode, state):
        """Shift+Enter sends the message."""
        if keyval == Gdk.KEY_Return and (state & Gdk.ModifierType.SHIFT_MASK):
            self._chat_handler.on_send()
            return True
        return False

    # ── Prompt callback ─────────────────────────────────────────────────────

    def _on_select_all(self):
        """Select all text in the input TextView."""
        buf = self._main_content.user_input.get_buffer()
        # select_range(insert, selection_bound) — place cursor at end so
        # Shift+click extends naturally from the end of the selection.
        buf.select_range(buf.get_end_iter(), buf.get_start_iter())
        self._main_content.user_input.grab_focus()

    def _on_prompt_selected(self, content):
        """Insert prompt content into the user input TextView at cursor position."""
        buffer = self._main_content.user_input.get_buffer()
        cursor_iter = buffer.get_iter_at_mark(buffer.get_insert())
        buffer.insert(cursor_iter, content)

    # ── Command handlers (Step 0.3) ────────────────────────────────────────

    def _on_command_text(self, session_key: str, text: str):
        """Display a command response text bubble in the current tab.

        Called by CommandHandler via on_display_text callback when a command
        returns response_text (e.g. error messages, help output).
        """
        chat_box = self._main_content.get_chat_box()
        if chat_box is None:
            return
        bubble = self._chat_render_handler.render_sync("DevelCakes", text, session_key)
        if bubble is not None:
            chat_box.append(bubble)


    # ── Command card display ──────────────────────────────────────────────────
    # SPEC-58 §2c: window._on_command_card is gone — no Pango card is built
    # from CommandHandler's response_card. CommandHandler keeps the
    # on_display_card slot; the wiring above passes a no-op lambda that
    # ignores the dict so the ctor signature never grows a required arg.

    def _wire_group_tool_callbacks(self) -> None:
        """Install agent_context, canvas, talk, and feed_card callbacks.

        agent_context runs on the caller's tool-loop thread. A peer edit uses
        cancel_peer (not cancel): cancel_peer marks only the peer session,
        then waits until that loop is idle. A self-edit does not cancel:
        the caller is the loop, and waiting for idle would deadlock. It edits
        the in-memory conversation and writes that back to the conversation file.
        Canvas hops to the GTK thread and waits. Talk does not touch GTK.
        """
        import threading
        import time

        from agent.special_agents import get_special_agent
        from agent.tools import (
            ToolResult,
            cancel_all_processes,
            set_agent_context_callback,
            set_canvas_callback,
            set_canvas_saved_callback,
            set_feed_card_callback,
            set_talk_callback,
            set_timer_callback,
        )

        def _peer_label(session_key: str) -> str:
            agent = get_special_agent(session_key)
            if agent is not None and getattr(agent, "display_name", ""):
                return agent.display_name
            return session_key.split(":", 1)[-1]

        def _stop_peer(peer, missing_error):
            rt = self._agent_runtime_handler.runtime_for(peer)
            if rt is None:
                return ToolResult(success=False, error=missing_error)
            was_active = rt.is_loop_active(peer)
            # An idle peer must not be added to _cancelled: that set is only
            # cleared when a running loop notices it, so a leftover mark
            # would cancel the peer's next turn.
            if was_active:
                rt.cancel_peer(peer)
            killed, _unkillable = cancel_all_processes(peer)
            idle = not rt.is_loop_active(peer)
            if not idle:
                for _ in range(50):
                    time.sleep(0.1)
                    if not rt.is_loop_active(peer):
                        idle = True
                        break
            if not idle:
                return ToolResult(success=False, error="peer loop still active")
            return {"was_active": was_active, "killed": killed}

        def _note(peer, text):
            def _ui(payload=text):
                try:
                    self._show_context_note(peer, payload)
                except Exception:
                    logger.exception("agent_context note failed for %s", peer)
                return False

            GLib.idle_add(_ui)

        def _edit_output(peer, label, result, verb):
            if not result.get("ok") and int(result.get("messages_removed", 0)) == 0:
                return ToolResult(
                    success=False,
                    error=result.get("error") or "could not edit",
                )
            removed = int(result.get("messages_removed", 0))
            kept = int(result.get("messages_kept", 0))
            indexes = result.get("removed_text") or "none"
            freed = int(result.get("tokens_freed", 0))
            if result.get("persisted"):
                file_bit = "Wrote the conversation file."
            elif removed:
                file_bit = "The conversation file was not written."
            else:
                file_bit = "Nothing changed."
            text = (
                f"{verb} {label}. Removed {removed} messages ({indexes}), "
                f"kept {kept}. Freed ~{freed} tokens. {file_bit}"
            )
            if removed:
                _note(
                    peer,
                    f"Edited context. Removed {removed} messages, "
                    f"freed ~{freed} tokens. {file_bit}",
                )
            if not result.get("ok"):
                return ToolResult(
                    success=False,
                    error=(
                        text
                        + " Do not repeat these indexes; the in-memory conversation already changed."
                    ),
                )
            return ToolResult(success=True, output=text)

        def _agent_context(_caller, peer, action, focus, spec=None):
            own = _caller == peer
            handler = self._agent_runtime_handler
            label = _peer_label(peer)

            if action == "inspect":
                result = handler.inspect_conversation(peer, protect_open_turn=own)
                if not result.get("ok"):
                    return ToolResult(
                        success=False,
                        error=result.get("error") or "could not inspect",
                    )
                return ToolResult(success=True, output=result.get("output") or "")

            if own:
                # This call is on the loop thread. Do not cancel or wait.
                if action == "clear":
                    result = handler.trim_own_conversation(peer)
                    out = _edit_output(
                        peer, label, result, "cleared finished context on",
                    )
                elif action == "compact":
                    result = handler.compact_conversation(
                        peer, focus or "", protect_open_turn=True,
                    )
                    if not isinstance(result, dict):
                        return ToolResult(success=False, error="could not compact")
                    removed = int(result.get("messages_removed", 0))
                    freed = int(result.get("tokens_freed", 0))
                    persisted = bool(result.get("persisted"))
                    file_bit = (
                        "Wrote the conversation file."
                        if persisted
                        else "The conversation file was not written."
                    )
                    if removed or freed:
                        _note(
                            peer,
                            f"Compacted own context. Removed {removed} messages, "
                            f"freed ~{freed} tokens. {file_bit}",
                        )
                    text = (
                        f"compacted {label}. Removed {removed} messages, "
                        f"freed ~{freed} tokens. {file_bit} "
                        "The open turn was kept."
                    )
                    out = (
                        ToolResult(success=True, output=text)
                        if persisted
                        else ToolResult(success=False, error=text)
                    )
                elif action == "edit":
                    out = _edit_output(
                        peer,
                        label,
                        handler.edit_conversation(peer, spec, protect_open_turn=True),
                        "edited",
                    )
                else:
                    return ToolResult(
                        success=False,
                        error="action must be clear, compact, inspect, or edit",
                    )
                return out

            if action == "edit":
                preview = handler.plan_conversation_edit(
                    peer, spec, protect_open_turn=False,
                )
                if not preview.get("ok"):
                    return ToolResult(
                        success=False,
                        error=preview.get("error") or "could not edit",
                    )
                stopped = _stop_peer(peer, "could not edit")
                if isinstance(stopped, ToolResult):
                    return stopped
                result = handler.edit_conversation(peer, spec, protect_open_turn=False)
                if not result.get("ok") and int(result.get("messages_removed", 0)) == 0:
                    err = result.get("error") or "could not edit"
                    return ToolResult(
                        success=False,
                        error=f"{err}. The peer was stopped; messages were not changed.",
                    )
                state = "Stopped an active loop." if stopped["was_active"] else "Agent was idle."
                killed_bit = f" killed={stopped['killed']}." if stopped["killed"] else ""
                edited = _edit_output(peer, label, result, "edited")
                if edited.success:
                    edited = ToolResult(
                        success=True,
                        output=f"{edited.output} {state}{killed_bit}",
                    )
                return edited

            missing = "could not clear" if action == "clear" else "could not compact"
            stopped = _stop_peer(peer, missing)
            if isinstance(stopped, ToolResult):
                return stopped
            state = "Stopped an active loop." if stopped["was_active"] else "Agent was idle."
            killed_bit = f" killed={stopped['killed']}." if stopped["killed"] else ""
            if action == "clear":
                ok = handler.clear_conversation(peer)
                if not ok:
                    return ToolResult(success=False, error="could not clear")

                def _ui_clear():
                    try:
                        self._clear_chat_box(peer)
                    except Exception:
                        logger.exception("agent_context clear UI failed for %s", peer)
                    return False

                GLib.idle_add(_ui_clear)
                return ToolResult(
                    success=True,
                    output=(
                        f"cleared {label}. {state}{killed_bit} "
                        "The next delegation is the whole brief."
                    ),
                )
            result = handler.compact_conversation(peer, focus or "")
            if not isinstance(result, dict):
                return ToolResult(success=False, error="could not compact")

            def _ui_compact(payload=result):
                try:
                    self._show_compact_bubble(peer, payload)
                except Exception:
                    logger.exception("agent_context compact UI failed for %s", peer)
                return False

            GLib.idle_add(_ui_compact)
            removed = int(result.get("messages_removed", 0))
            freed = int(result.get("tokens_freed", 0))
            return ToolResult(
                success=True,
                output=(
                    f"compacted {label}. {state}{killed_bit} "
                    f"Removed {removed} messages, freed ~{freed} tokens."
                ),
            )

        def _canvas(_session_key, slug, html):
            return self._canvas_open_html(slug, html)

        def _talk(text):
            from utils.speech import speak
            return speak(text)

        set_agent_context_callback(_agent_context)
        set_canvas_callback(_canvas)
        set_canvas_saved_callback(self._on_canvas_saved)
        set_talk_callback(_talk)
        set_feed_card_callback(self._post_feed_card)
        set_timer_callback(self._schedule_timer)

    # ── Canvas open path (SPEC-72) ─────────────────────────────────────
    # Single canvas-construction site. Tool callers run off the main
    # thread (idle hop + wait); card clicks run ON the main thread, where
    # idle_add+wait would deadlock — the threading check is the SOLE
    # branch selector (audit v2 BUG #1: is_owner() is NOT equivalent).
    # No session_key is stamped (SPEC-71 refusal preserved).

    def _canvas_open_html(self, slug, html):
        from agent.tools import ToolResult

        if threading.current_thread() is threading.main_thread():
            box: dict = {}
            self._canvas_ui_body(slug, html, box)
            self._refresh_canvases_tab()
            if box.get("error"):
                return ToolResult(success=False, error=str(box["error"]))
            if box.get("degraded"):
                return ToolResult(success=True, output=f"opened canvas {slug} (scripts off)")
            return ToolResult(success=True, output=f"opened canvas {slug}")
        done = threading.Event()
        box = {}

        def _ui():
            try:
                self._canvas_ui_body(slug, html, box)
            finally:
                done.set()
                # Refresh AFTER done.set(), never inside the open try
                # (audit BUG #4): a refresh failure logs only.
                self._refresh_canvases_tab()
            return False

        GLib.idle_add(_ui)
        if not done.wait(2.0):
            return ToolResult(success=False, error="canvas UI did not open")
        if box.get("error"):
            return ToolResult(success=False, error=str(box["error"]))
        if box.get("degraded"):
            return ToolResult(success=True, output=f"opened canvas {slug} (scripts off)")
        return ToolResult(success=True, output=f"opened canvas {slug}")

    def _canvas_ui_body(self, slug, html, box):
        try:
            key = f"canvas:{slug}"
            self._main_content.create_chat_tab(key, slug)
            surface = self._chat_render_handler.surface_for_mount(key)
            if surface is None:
                box["error"] = "canvas surface did not mount"
                return
            surface.clear()
            live = getattr(surface, "is_live_enabled", None)
            if not callable(live) or not live():
                from render.sanitize import sanitize_agent_html
                surface.append_message(
                    "agent", sanitize_agent_html(html), agent_name=slug,
                )
                box["degraded"] = True
            else:
                live_id = surface.append_live(html, agent_name=slug,
                                              fullbleed=True)
                if live_id is None:
                    box["error"] = "canvas surface is destroyed"
                else:
                    box["live_id"] = live_id
        except Exception as exc:  # noqa: BLE001 — surface as tool error
            box["error"] = f"{type(exc).__name__}: {exc}"

    def _refresh_canvases_tab(self) -> None:
        tab = getattr(self, "_canvases_tab", None)
        if tab is None:
            return
        try:
            tab.refresh()
        except Exception:  # noqa: BLE001 — refresh never flips success
            logger.exception("canvases refresh failed")

    def _on_canvas_saved(self, meta) -> None:
        """Post-save hook (group_tools, tool thread): refresh on main."""
        GLib.idle_add(lambda: self._refresh_canvases_tab())

    def _on_canvas_action(self, action, slug) -> None:
        """Card click → resolve current project at click time, dispatch."""
        path = self._project_handler.get_active_project_path()
        if not path:
            return
        if action == "open":
            self._on_canvas_open(path, slug)
        elif action == "delete":
            self._on_canvas_delete(path, slug)
        # unknown actions ignored (feed precedent)

    def _on_canvas_open(self, project_path: str, slug: str) -> None:
        """Card click → replay through the EXISTING _canvas path."""
        from utils.canvas_store import read_canvas
        html = read_canvas(project_path, slug)
        if html is None:
            self._on_command_text("", f"canvas: could not read {slug}")
            return
        self._canvas_open_html(slug, html)

    def _on_canvas_delete(self, project_path: str, slug: str) -> None:
        from utils.canvas_store import delete_canvas
        if delete_canvas(project_path, slug):
            self._canvases_tab.refresh()
        else:
            self._on_command_text("", f"canvas: could not delete {slug}")

    def _post_feed_card(self, session_key: str, fields: dict) -> "ToolResult":
        """feed_card tool callback — build a FeedCardData and add it to the feed.

        Runs on the caller's tool-loop thread. FeedHandler.add_card assigns
        the id synchronously but defers ALL GTK work — the card widget build
        AND the batch-bar update — to the main loop via GLib.idle_add, so no
        idle hop and no event wait are needed here — unlike _canvas, which
        must wait for a surface to mount.

        project_name and tab_key come from DIFFERENT sources BY DESIGN
        (SPEC-12 R7 + the SP5b divergence pin): project_name is the ACTIVE
        project (the card feeds where the PM is looking); tab_key is the
        emitting agent's own mounted tab (where the turn rendered). Do not
        unify them.
        """
        from datetime import UTC, datetime

        from agent.special_agents import get_special_agent
        from agent.tools import ToolResult
        from models.feed_card import FeedCardData

        project_name = self._project_handler.get_active_project_name()
        if not project_name:
            # BUG #3: the turn guard (turn_ui.py) reads the agent runtime's
            # `_active_project`; when it is set but the project handler
            # reports none, fall back to the runtime's project so the card is
            # not silently dropped (agent_action card already suppressed).
            arh = self._agent_runtime_handler  # however window holds it
            if arh is not None and getattr(arh, "_active_project", None):
                project_name = arh._active_project[0]
        if not project_name:
            return ToolResult(success=False, error="feed_card needs an open project")
        agent_def = get_special_agent(session_key)
        author = (
            agent_def.display_name
            if agent_def is not None and getattr(agent_def, "display_name", "")
            else session_key.split(":", 1)[-1]
        )
        card = FeedCardData(
            card_type=fields["card_type"],
            source="agent",
            title=fields["title"],
            body=fields["body"],
            author=author,
            timestamp=datetime.now(UTC),
            project_name=project_name,
            file_path=fields["file_path"] or None,
            additions=fields["additions"],
            deletions=fields["deletions"],
            task_id=fields["task_id"] or None,
            metadata={
                "session_key": session_key,
                "tab_key": self._agent_runtime_handler._reply_key(session_key),
            },
        )
        card_id = self._feed_handler.add_card(card)
        return ToolResult(
            success=True,
            output=f"posted {card.card_type} card {card_id}",
        )

    # ── Timer tool scheduler (SPEC-52) ────────────────────────────────────
    # Contract: agent/group_tools.py set_timer/cancel_timer handlers validate
    # and call _timer_cb → self._schedule_timer. Scheduling state is
    # per-project UI/session state; the agent layer only sees a fire-payload
    # callback (same split as feed_card).

    def _arm_timer(self, timer: dict) -> object:
        """Arm a GLib source for a persisted timer (caller must be on a
        thread safe for GLib scheduling — the main loop for fires, the
        idle-hop for tool-loop calls). Returns the GLib source id."""
        from datetime import datetime
        try:
            fires_at = datetime.fromisoformat(timer["fires_at"])
            delay_ms = max(0, int((fires_at - datetime.now()).total_seconds() * 1000))
        except (KeyError, TypeError, ValueError):
            delay_ms = 0
        src = GLib.timeout_add(delay_ms, lambda: self._fire(timer))
        with self._timer_lock:
            self._timer_sources[timer["id"]] = src
        return src

    def _schedule_timer(self, caller_sk: str, target_sk, timer: dict) -> "ToolResult":
        """set_timer/cancel_timer callback. May run on a tool-loop thread;
        arm via an idle_add hop (the _canvas pattern)."""
        from datetime import datetime
        from agent.tools import ToolResult
        from utils.timer_store import add_timer, remove_timer
        project_path = self._project_handler.get_active_project_path()
        if not project_path:
            return ToolResult(success=False, error="no project open")
        if target_sk is None:
            timer_id = timer.get("timer_id")
            if not timer_id:
                return ToolResult(success=False, error="cancel_timer needs a timer id")
            with self._timer_lock:
                src = self._timer_sources.pop(timer_id, None)
            if src is not None:
                GLib.source_remove(src)
            if not remove_timer(project_path, timer_id):
                return ToolResult(
                    success=False, error="cancel_timer: timer not found in store",
                )
            return ToolResult(success=True, output=f"cancelled timer {timer_id}")
        saved = add_timer(
            project_path,
            target=target_sk,
            prompt=timer.get("prompt", ""),
            fires_at=timer.get("fires_at", ""),
            repeat=timer.get("repeat", ""),
        )
        if saved is None:
            return ToolResult(success=False, error="set_timer: could not persist timer")
        done = threading.Event()
        box: dict = {}

        def _ui():
            try:
                box["source"] = self._arm_timer(saved)
            except Exception as exc:  # noqa: BLE001
                box["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                done.set()
            return False

        GLib.idle_add(_ui)
        if not done.wait(2.0):
            remove_timer(project_path, saved["id"])
            return ToolResult(success=False, error="set_timer UI did not arm")
        if box.get("error"):
            remove_timer(project_path, saved["id"])
            return ToolResult(success=False, error=str(box["error"]))
        return ToolResult(success=True, output=f"scheduled timer {saved['id']}")

    def _deliver_timer(self, timer: dict) -> None:
        """Deliver a timer payload as a normal agent turn."""
        target = timer.get("target", "")
        if not target:
            return
        # SPEC-58 r4 chunk 2: the _get_runtime guard can raise (RuntimeError
        # "No provider configured — ..." / "No API key configured for
        # provider ..."). _deliver_timer runs inside a GLib timeout
        # callback (_fire / the re-arm path) — a raise here kills the
        # source. Warn and surface in the visible tab instead.
        try:
            self._agent_runtime_handler.send_to_special_agent(
                target, f"[timer {timer['id']}]: {timer.get('prompt', '')}",
            )
        except Exception as exc:
            logger.warning(
                "[timer] Delivery failed for %r: %s", timer.get("id"), exc)
            self._show_feed_send_error(target, exc)

    def _show_feed_send_error(self, session_key: str, exc: Exception) -> None:
        """SPEC-58 r4 chunk 2: surface a failed send in the chat, window-side.

        Best-effort counterpart of chat_handler._show_send_error: renders
        a "System" bubble under the CURRENTLY VISIBLE tab's key (read at
        run time — the user can switch tabs between dispatch and callback),
        falling back to the send target when no tab is focused. Under R1
        (render_sync returns None ALWAYS — the surface owns the widget
        tree) the render call alone IS the surface; nothing is appended.
        Problems are logged, never raised (runs inside GTK callbacks).
        """
        try:
            if self._chat_render_handler is None:
                return
            current_key = self._main_content.get_current_session_key()
            self._chat_render_handler.render_sync(
                "System",
                f"Send failed: {exc}",
                current_key or session_key,
            )
        except Exception:
            logger.exception(
                "[window] Could not surface the send failure for %r", session_key)

    def _fire(self, timer: dict) -> bool:
        """GLib timeout source callback — runs ON the main loop. Returns
        False (source removed); daily timers re-arm a fresh source."""
        from datetime import datetime, timedelta
        from utils.timer_store import load_timers, remove_timer, save_timers
        timer_id = timer.get("id")
        project_path = self._project_handler.get_active_project_path()
        if timer.get("repeat") == "daily":
            try:
                next_fires = datetime.fromisoformat(timer["fires_at"]) + timedelta(days=1)
            except (KeyError, TypeError, ValueError):
                next_fires = datetime.now() + timedelta(days=1)
            timer["fires_at"] = next_fires.isoformat()
            if project_path:
                timers = load_timers(project_path)
                updated = [
                    t if t.get("id") != timer_id else dict(timer) for t in timers
                ]
                save_timers(project_path, updated)
            self._arm_timer(timer)
            self._deliver_timer(timer)
            return False
        # one-shot
        if project_path and timer_id:
            remove_timer(project_path, timer_id)
        if timer_id:
            with self._timer_lock:
                self._timer_sources.pop(timer_id, None)
        self._deliver_timer(timer)
        return False

    def _post_expired_card(self, timer: dict) -> None:
        """Post an agent_action card for a one-shot that expired offline."""
        from datetime import UTC, datetime
        from agent.special_agents import get_special_agent
        from models.feed_card import FeedCardData
        project_name = self._project_handler.get_active_project_name() or ""
        card = FeedCardData(
            card_type="agent_action",
            source="agent",
            title=f"Timer {timer['id']} expired offline",
            body=(
                f"A timer scheduled for {timer.get('fires_at')} targeting "
                f"{timer.get('target')} expired while the app was closed. "
                f"Prompt: {timer.get('prompt', '')[:500]}"
            ),
            author="system",
            timestamp=datetime.now(UTC),
            project_name=project_name,
            file_path=None,
            additions=None,
            deletions=None,
            task_id=None,
            metadata={"session_key": "system", "tab_key": None},
        )
        self._feed_handler.add_card(card)

    def _boot_sweep_timers(self, project_name: str, project_path: str) -> None:
        """Called on project open (set_on_project_opened). Arm future timers,
        re-arm past daily timers for the next day, and turn stale one-shots
        into 'expired offline' feed cards."""
        from datetime import datetime, timedelta
        from utils.timer_store import STALE_GRACE, load_timers, remove_timer, save_timers
        now = datetime.now()
        for timer in load_timers(project_path or ""):
            try:
                fires_at = datetime.fromisoformat(timer.get("fires_at", ""))
            except (TypeError, ValueError):
                continue
            if fires_at > now:
                self._arm_timer(timer)
            elif timer.get("repeat") == "daily":
                next_fires = fires_at
                while next_fires <= now:
                    next_fires += timedelta(days=1)
                timer["fires_at"] = next_fires.isoformat()
                timers = load_timers(project_path)
                updated = [
                    t if t.get("id") != timer.get("id") else dict(timer)
                    for t in timers
                ]
                save_timers(project_path, updated)
                self._arm_timer(timer)
            elif (now - fires_at).total_seconds() > STALE_GRACE:
                self._post_expired_card(timer)
                remove_timer(project_path, timer.get("id"))
            else:
                # within the grace window — fire immediately
                remove_timer(project_path, timer.get("id"))
                self._deliver_timer(timer)

    def _clear_chat_box(self, session_key: str) -> None:
        """Empty the chat surface for a session. /clear UI side effect.

        SPEC-19 SP4 follow-up (the /clear UI plane): the surface clears
        ITSELF in place — ChatRenderHandler.clear_surface resets the
        surface's rows/live-sections/stream state and reloads an empty
        document. The old behavior (stripping the chat box's GTK children)
        only UNMOUNTED the cached surface; the very next render re-mounted
        the SAME surface with every old bubble still in it, so the cleared
        conversation never visually left. A session with no open tab still
        no-ops (nothing to clear — the data plane already deleted history).

        Runs on the main thread (the caller is cmd_clear, dispatched via
        CommandHandler which is on the main thread when called from the
        chat input).
        """
        chat_box = self._main_content.get_chat_box_for_session(session_key)
        if chat_box is None:
            logger.debug("_clear_chat_box: no chat box for session %s", session_key)
            return
        self._chat_render_handler.clear_surface(session_key)
        logger.info("Cleared chat surface for session %s", session_key)

    def _show_compact_bubble(self, session_key: str, result: dict) -> None:
        """Render a "🧹 Compacted" bubble into the session's chat box.

        Spec: docs/specs/SPEC-CONTEXT-UI-COMPACT-LLM-2026-07-10.md §3.2.

        Mirrors _clear_chat_box's pattern (resolves chat_box, appends).
        Uses ChatRenderHandler.render_sync to build the bubble. No-op
        if the chat box isn't available (user closed the tab).
        """
        chat_box = self._main_content.get_chat_box_for_session(session_key)
        if chat_box is None:
            logger.debug("_show_compact_bubble: no chat box for %s", session_key)
            return
        removed = int(result.get("messages_removed", 0))
        freed = int(result.get("tokens_freed", 0))
        text = (
            f"🧹 Compacted. Removed {removed} message"
            f"{'s' if removed != 1 else ''}, freed ~{freed:,} tokens."
        )
        bubble = self._chat_render_handler.render_sync(
            "Agent", text, session_key, agent_name=None
        )
        if bubble is not None:
            chat_box.append(bubble)

    def _show_context_note(self, session_key: str, text: str) -> None:
        """One line in the chat after a surgical context edit.

        The old bubbles stay. The note says the model's context and the
        conversation file changed. Runs on the main thread.
        """
        chat_box = self._main_content.get_chat_box_for_session(session_key)
        if chat_box is None:
            logger.debug("_show_context_note: no chat box for %s", session_key)
            return
        bubble = self._chat_render_handler.render_sync(
            "Agent", text, session_key, agent_name=None
        )
        if bubble is not None:
            chat_box.append(bubble)

    # ── Connect toggle ──────────────────────────────────────────────────────

    def _init_bridge_toolbar_state(self) -> None:
        """SPEC-15 SP2 BUG#6: honest toolbar bridge state at construction.

        'unconfigured' when the store has no token+chat_id, else
        'disconnected' (a ready-but-idle bridge). Runs before any click so the
        button never advertises a transport that cannot exist.
        """
        main = getattr(self, "_main_content", None)
        if main is None:
            return
        try:
            from utils import telegram_store

            configured = telegram_store.is_configured(
                telegram_store.load_bridge_config()
            )
        except Exception:
            logger.exception("failed to read Telegram bridge config at startup")
            configured = False
        main.set_telegram_bridge_state(
            "disconnected" if configured else "unconfigured"
        )

    def _on_connect_clicked(self, *args):
        """Connect / Disconnect — toggles the Telegram bridge (SPEC-15 SP2).

        Honest-state contract:
          - not configured → gray 'No transport (configure in Settings)', no bridge
          - configured + idle → start_bridge() (state signals drive the toolbar)
          - connected/connecting → stop_bridge()
        All state-driven label/markup changes come back through
        _on_bridge_state_change (the bridge marshals to the main thread).
        """
        from utils import telegram_store
        cfg = telegram_store.load_bridge_config()
        main = getattr(self, "_main_content", None)
        if not telegram_store.is_configured(cfg):
            if main is not None:
                main.set_telegram_bridge_state("unconfigured")
            logger.info(
                "Connect pressed — Telegram bridge not configured "
                "(set a token + pair in Settings)"
            )
            return

        bridge = getattr(self, "_bridge_handler", None)
        if bridge is None:
            logger.warning("Connect pressed but no bridge handler wired")
            return
        # connected/connecting → stop; anything else → start.
        if bridge.is_connected() or bridge.state == "connecting":
            bridge.stop_bridge()
        else:
            bridge.start_bridge()

    def _resolve_live_bridge_call(self, call_id: str, approved: bool) -> None:
        """SPEC-19 SP4 Part C: forward a card answer to the live surface's
        bridge (resolves the page's pending Promise). Runs on the main thread
        (approve_exec's caller). Fault-tolerant: a missing/unwired surface
        logs and drops — the page Promise simply never resolves (safe)."""
        try:
            self._chat_render_handler.resolve_bridge_call(call_id, approved)
        except Exception:
            logger.exception("live-bridge resolve failed for %s", call_id)

    def _on_agent_response(self, session_key, text, project_name):
        """SPEC-15 SP3b: composed ARH response callback.

        The ARH exposes ONE set_on_agent_response slot (already used by the
        agent-command handler). We compose here: keep that behavior, AND mirror
        Supervisor replies to the phone. _bridge_handler is resolved lazily
        (it is built after the ARH); a bridge fault must NEVER break the
        response pipeline.
        """
        routed = self._agent_command_handler.on_agent_response(session_key, text, project_name)
        bridge = getattr(self, "_bridge_handler", None)
        if bridge is not None:
            try:
                bridge.on_supervisor_reply(session_key, text)
            except Exception:
                logger.exception("Telegram bridge reply mirror failed (ignored)")
        if isinstance(routed, (set, frozenset)):
            return set(routed)
        return set()

    def _remote_stop_all(self) -> None:
        """SPEC-15 SP4: the phone-confirmed stop-all action.

        Runs the SAME halt the toolbar uses (stop_all_agents() + stop_bridge())
        but WITHOUT the GTK confirm dialog — the phone already confirmed by
        typing the exact word. Injected into the bridge via
        set_stop_all_handler (no window import inside the bridge).
        """
        arh = getattr(self, "_agent_runtime_handler", None)
        if arh is not None:
            arh.stop_all_agents()
        else:
            logger.warning("Remote stop-all confirmed but no AgentRuntimeHandler")
        bridge = getattr(self, "_bridge_handler", None)
        if bridge is not None:
            bridge.stop_bridge()

    def _remote_status_summary(self) -> str:
        """SPEC-15 SP4: compact /status text for the phone.

        Built from the SAME project data the in-app /status reads (single
        status model — no second source of truth). Honest when no project
        is open.
        """
        ph = getattr(self, "_project_handler", None)
        if ph is None:
            return "No project data available."
        name = ph.get_active_project_name()
        if not name:
            return "No active project."
        try:
            members = ph.get_project_members(name)
        except Exception:
            logger.exception("remote status summary failed")
            return f"Project: {name} (status unavailable)"
        return (f"Project: {name}\n"
                f"Members: {len(members)}")

    def _on_bridge_state_change(self, state: str) -> None:
        """Drive the toolbar + honesty feed card from bridge state.

        The bridge invokes this on the GTK main thread (its transport
        callbacks are already dispatched via GLib.idle_add), so the toolbar
        update is safe here.
        """
        main = getattr(self, "_main_content", None)
        if main is not None:
            main.set_telegram_bridge_state(state)
        if state == "error":
            # BUG#1 (SP2 audit): a bridge refusal that already emitted a
            # SPECIFIC notice (e.g. "Supervisor agent not registered") must not
            # ALSO emit the generic "check the bot token and pairing" card —
            # that would misattribute the failure. Consume the pending flag.
            if getattr(self, "_bridge_notice_pending", False):
                self._bridge_notice_pending = False
            else:
                self._emit_bridge_error_card()

    def _emit_bridge_error_card(self) -> None:
        """SPEC-15 §4 honesty: a bridge failure surfaces a feed card."""
        self._emit_bridge_card(
            title="Telegram bridge offline",
            body=(
                "The Telegram bridge could not connect. Check the bot token "
                "and pairing in Settings → Telegram Bridge."
            ),
        )

    def _emit_bridge_notice_card(self, title: str, body: str) -> None:
        """BUG#1 (SP2 audit): a SPECIFIC bridge notice (e.g. the Supervisor is
        not registered). Distinct title/body so the reason is never
        misattributed to a bad token by the generic offline card. Marks the
        notice pending so the ERROR-state transition it triggers does not ALSO
        emit the generic card.
        """
        self._bridge_notice_pending = True
        self._emit_bridge_card(title=title, body=body)

    def _emit_startup_check_card(self) -> None:
        """SPEC-22: one feed card when startup configuration looks wrong.

        A clean install emits nothing. Warnings (missing Brave key, fallback
        name that is not a card, keyless DecisionModel) become one card.
        """
        try:
            from utils.startup_checks import startup_warnings
            warnings = startup_warnings()
        except Exception:
            logger.exception("startup sanity check failed")
            return
        if not warnings:
            return
        body = "\n".join(f"- {item}" for item in warnings)
        self._emit_bridge_card(
            title=f"Startup checks: {len(warnings)} warning(s)",
            body=body,
        )

    def _emit_bridge_card(self, *, title: str, body: str) -> None:
        """Build + add a telegram-bridge feed card (shared by both emitters)."""
        try:
            from datetime import UTC, datetime

            from models.feed_card import FeedCardData

            fh = getattr(self, "_feed_handler", None)
            if fh is None:
                return
            project_name = "(none)"
            ph = getattr(self, "_project_handler", None)
            if ph is not None:
                project_name = ph.get_active_project_name() or "(none)"
            card = FeedCardData(
                card_type="system",
                source="system",
                title=title,
                body=body,
                author="Telegram bridge",
                timestamp=datetime.now(UTC),
                project_name=project_name,
                metadata={"origin": "telegram-bridge"},
            )
            fh.add_card(card)
        except Exception:
            logger.exception("failed to emit Telegram bridge feed card")

    def _on_stop_all_clicked(self, *args):
        """■ Stop All — confirm, then halt every agent (SPEC-09 SP3).

        Confirm-first: a mis-click here cancels every in-flight turn, kills
        process groups and aborts checkpoints — expensive to undo. Dialog
        infrastructure mirrors _show_auto_accept_warning (one-shot
        _dispatched guard against the close-triggered second response).
        The ARH callback resolves LAZILY inside the confirm branch — the
        toolbar (and this method's wiring) is constructed BEFORE
        AgentRuntimeHandler exists.
        """
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text="Stop all agents?",
            secondary_text=(
                "Every in-flight agent turn will be cancelled, every spawned "
                "process group killed (SIGTERM → SIGKILL). This cannot be undone."
            ),
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Stop All", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        _dispatched = [False]

        def _on_response(_dialog, response):
            if _dispatched[0]:
                return
            _dispatched[0] = True
            if response == Gtk.ResponseType.OK:
                arh = self._agent_runtime_handler
                if arh is not None:
                    arh.stop_all_agents()
                else:
                    logger.warning("Stop All confirmed but no AgentRuntimeHandler — no-op")
                # SPEC-15: stop-all drops the bridge.
                bridge = getattr(self, "_bridge_handler", None)
                if bridge is not None:
                    bridge.stop_bridge()
            self._stop_all_dialog = None
            _dialog.close()

        dialog.connect("response", _on_response)
        # Keep a ref so the dialog stays up, and present() so it comes
        # forward over the chat surface.
        self._stop_all_dialog = dialog
        dialog.present()

    # ── Agent Dashboard actions (SPEC-AGENT-DASHBOARD §2.3) ───────────────

    def _refresh_agent_dashboard(self) -> None:
        """Rebuild the dashboard rows from the active project's local members.

        Row data only — the view paints. One agent, one row, keyed by
        `agent:<slug>`. A missing breakdown is an em dash, never 0%.
        No open project: every registered local agent gets a row.
        """
        dash = getattr(self, "_agent_dashboard", None)
        if dash is None or self._agent_runtime_handler is None:
            return
        from ui.agent_dashboard_model import local_member_keys
        from models.colors import color_for_special_agent
        handler = self._agent_runtime_handler
        registered = handler.get_special_agents()
        project = None
        if self._project_handler is not None:
            project = self._project_handler.get_active_project_name()
        if project:
            keys = local_member_keys(
                self._project_handler.get_project_members(project),
                registered,
            )
        else:
            keys = list(registered)
        rows = []
        for sk in keys:
            name = registered.get(sk) or sk
            agent_def = handler.get_special_agent_def(sk)
            role = getattr(agent_def, "role", "") if agent_def is not None else ""
            rt = handler.runtime_for(sk)
            busy = rt is not None and rt.is_loop_active(sk)
            bd = handler.get_last_breakdown(sk)
            pct = None if not isinstance(bd, dict) else bd.get("usage_percent")
            rows.append({
                "session_key": sk,
                "name": name,
                "role": role,
                "usage_percent": pct,
                "busy": busy,
                "color": color_for_special_agent(role if isinstance(role, str) else ""),
            })
        dash.set_rows(rows)

    def _on_dashboard_compact(self, session_key: str) -> None:
        """Compact one agent's conversation from its dashboard row.

        Synchronous on the GTK thread — the same call `/compact` makes. A
        busy loop passes protect_open_turn=True so the open turn is kept.
        The cached breakdown is ALWAYS dropped afterwards: the pre-action
        percent would lie, so the row shows an em dash until the next model
        call. The returned dict is not inspected (a no-op compact still
        leaves the honest em dash).
        """
        handler = self._agent_runtime_handler
        if handler is None:
            return
        rt = handler.runtime_for(session_key)
        busy = rt is not None and rt.is_loop_active(session_key)
        handler.compact_conversation(
            session_key, "", protect_open_turn=busy,
        )
        handler.forget_breakdown(session_key)
        self._refresh_agent_dashboard()

    def _on_dashboard_clear(self, session_key: str) -> None:
        """Ask before wiping one agent's conversation from its dashboard row.

        Clear while the loop is active does not call clear_conversation — the
        row's button is insensitive, and this method also refuses.
        """
        handler = self._agent_runtime_handler
        if handler is None:
            return
        rt = handler.runtime_for(session_key)
        if rt is not None and rt.is_loop_active(session_key):
            self._refresh_agent_dashboard()
            return
        name = handler.get_special_agents().get(session_key, session_key)
        self._confirm_clear_agent(session_key, name)

    def _confirm_clear_agent(self, session_key: str, name: str) -> None:
        """Clear-confirm dialog — mirrors _on_stop_all_clicked's pattern.

        One-shot `_dispatched` guard against the close-triggered second
        response, WARNING type, default CANCEL. OK is the only path into
        clear_conversation. clear_conversation returns False when the loop
        became active between the insensitive check and the confirm; in that
        case the cached breakdown is kept (the wipe did not happen) and the
        refresh still runs so the row shows working and Clear goes
        insensitive.
        """
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Clear {name}'s context?",
            secondary_text="The conversation is wiped. This cannot be undone.",
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Clear", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        _dispatched = [False]

        def _on_response(_dialog, response):
            if _dispatched[0]:
                return
            _dispatched[0] = True
            if response == Gtk.ResponseType.OK:
                handler = self._agent_runtime_handler
                if handler is not None:
                    ok = handler.clear_conversation(session_key)
                    if ok:
                        handler.forget_breakdown(session_key)
                else:
                    logger.warning(
                        "Clear confirmed but no AgentRuntimeHandler — no-op"
                    )
            self._clear_agent_dialog = None
            _dialog.close()
            # Refresh either way: a refused clear leaves the row on "working".
            self._refresh_agent_dashboard()

        dialog.connect("response", _on_response)
        # Keep a ref so the dialog stays up while open, and present() so it
        # comes forward over the chat surface.
        self._clear_agent_dialog = dialog
        dialog.present()

    def _close_project_tab(self, name: str):
        """
        Close a project: return Projects tab in LeftPanel to picker view,
        close the project tab in main content, reset project state.
        """
        # 1. Reset project state (clears _active_project_name, fires on_project_closed callbacks)
        self._project_handler.close_project(name)
        # 2. Reparent FileTree back to Stack picker, destroy nested Notebook
        self._left_panel.close_project_view()
        # 3. Close the project tab in main content
        self._main_content.close_project_tab(name)
        # 4. Clear the feed bar
        self._on_feed_bar_update(None, 0)

    def _on_file_tree_navigate_back(self, project_name):
        """← back button in FileTree — close project view in LeftPanel."""
        if project_name:
            self._close_project_tab(project_name)

    def _on_feed_bar_update(self, project_name: str, member_count: int,
                            *, solo_target=None, auto_accept_level=None,
                            branch_name=None):
        """Update the project settings bar with all per-project state.

        Backward compatible: the four lifecycle call sites pass
        (project_name, member_count) and the remaining state is resolved here.
        """
        if not project_name:
            self._main_content.update_project_settings("", 0, None, "off", None)
            return
        # Resolve solo target from ProjectHandler (source of truth).
        if solo_target is None and self._project_handler is not None:
            solo_target = self._project_handler.get_solo_target(project_name)
        # Resolve auto-accept level from FeedHandler (source of truth).
        if auto_accept_level is None and self._feed_handler is not None:
            auto_accept_level = self._feed_handler.get_auto_accept_level()
        # Branch scheduling — Round 3 BUG #6: separate the TWO distinct reasons
        # a branch refresh might be needed from "a worker is already running".
        #   needs_resolution: the ACTIVE project's branch is not yet cached
        #                    (checked against the path-keyed cache, BUG #5).
        #   already_running:  a worker is in flight for the CURRENT request.
        if branch_name is None and self._project_handler is not None:
            active_path = self._project_handler.get_active_project_path() or ""
            cached_for_active = self._cached_branch_by_path.get(active_path)
            needs_resolution = cached_for_active is None
            already_running = self._branch_active_token is not None
            if needs_resolution and not already_running:
                self._schedule_branch_refresh(
                    project_name, member_count, solo_target, auto_accept_level
                )
            branch_name = cached_for_active
        self._main_content.update_project_settings(
            project_name, member_count, solo_target,
            auto_accept_level or "off", branch_name,
        )

    def _schedule_branch_refresh(self, project_name, member_count,
                                 solo_target, auto_accept_level):
        """Start a background branch lookup, guarded by a monotonic request token.

        All state transitions happen on the GTK thread. The worker only reads a
        captured project_path and reports back; it never mutates window state.
        """
        if self._branch_active_token is not None:
            return  # a worker is already in flight — don't stack a second one

        import os
        path = self._project_handler.get_active_project_path()
        if not path:
            return

        self._branch_request_token += 1
        token = self._branch_request_token
        self._branch_active_token = token
        self._branch_request_path = path

        import threading
        t = threading.Thread(
            target=self._resolve_branch_worker,
            args=(token, path, project_name, member_count,
                  solo_target, auto_accept_level),
            daemon=True,
        )
        t.start()

    def _resolve_branch_worker(self, token, path, project_name, member_count,
                               solo_target, auto_accept_level):
        """Background worker: resolve the branch for the CAPTURED path.

        Reads only `path` (captured) — never the live active project. On
        completion, dispatches a main-thread callback. If the token no longer
        matches, the result is DISCARDED.
        """
        branch = None
        try:
            from utils.git_ops import get_branch
            result = get_branch(path)
            # get_branch returns success=True with "(detached HEAD)" for detached;
            # failure (non-git, unborn) -> success=False -> None -> "—".
            branch = result.stdout if result.success else None
        except Exception:
            import logging
            logging.getLogger(__name__).exception("branch lookup failed for %s", path)
            branch = None
        from gi.repository import GLib
        GLib.idle_add(
            lambda: self._on_branch_result(token, path, project_name, member_count,
                                           solo_target, auto_accept_level, branch)
        )

    def _on_branch_result(self, token, path, project_name, member_count,
                          solo_target, auto_accept_level, branch):
        """GTK-thread callback applying a branch result IF it is still current.

        Round 3 BUG #2: ALL staleness + active-identity checks run BEFORE any
        state is mutated. A stale result can never write _cached_branch_by_path
        for the wrong project.
        """
        # Clear the in-flight marker (always — the worker has reported back).
        if token == self._branch_active_token:
            self._branch_active_token = None

        # 1) Superseded by a newer request OR the project closed/switch -> discard.
        if token != self._branch_request_token:
            return
        if path != self._branch_request_path:
            return

        # 2) Active project must still be the one we resolved for — check name
        #    AND path BEFORE writing the cache (BUG #2 / BUG #5).
        current_name = self._project_handler.get_active_project_name() \
            if self._project_handler else None
        if current_name != project_name:
            return
        current_path = self._project_handler.get_active_project_path() \
            if self._project_handler else None
        if current_path != path:
            return

        # All checks pass — safe to commit to the path-keyed cache (BUG #5).
        self._cached_branch_by_path[path] = branch
        self._on_feed_bar_update(project_name, member_count,
                                 solo_target=solo_target,
                                 auto_accept_level=auto_accept_level,
                                 branch_name=branch)

    def _on_project_closed(self, name: str) -> None:
        """Invalidate any in-flight branch request when a project closes.

        Round 3 BUG #1: defined as a NAMED method (not inserted into the existing
        tuple lambda, which cannot contain assignment statements). Registered as an
        ADDITIONAL callback via set_on_project_closed — the handler supports
        multiple open/close callbacks, so this runs alongside (not instead of)
        the existing feed/crabwatch/review shutdown lambdas.
        """
        self._branch_request_token += 1   # invalidate any in-flight worker
        self._branch_active_token = None
        self._branch_request_path = None

    def _on_project_opened(self, name: str, path: str) -> None:
        """Invalidate in-flight branch state when a project opens or switches.

        Round 3 BUG #2: FIX-2 only invalidated on CLOSE. A project A->B switch
        without opening invalidation could let A's in-flight worker apply A's
        branch to B. This named method is registered as an ADDITIONAL
        set_on_project_opened callback (handler fires cb(name, path) at line 132).

        NOTE: the path-keyed cache (BUG #5) is deliberately NOT cleared here —
        switching back to A should reuse A's cached branch. Only the in-flight
        marker is invalidated so a stale worker result cannot land.

        BUILD-TIME FIX (Round 4 BUG #1): after invalidation, also re-run
        _on_feed_bar_update so the newly opened project gets its branch
        scheduled even if a previous worker was in flight.
        """
        self._branch_request_token += 1
        self._branch_active_token = None
        self._branch_request_path = None
        # Re-evaluate the bar for the newly active project (BUILD-TIME FIX Round 4).
        try:
            members = self._project_handler.get_project_members(name) \
                if self._project_handler else []
            self._on_feed_bar_update(name, len(members))
        except Exception:
            logger.exception("Failed to re-evaluate settings bar on project open")
        # SPEC-68 §2.2: persist the now-active project. open_project raises on
        # a failed open and only then reaches this callback, so a failed open
        # is never written.
        self._save_ui_state_safely()

    # ── Source view wiring (SPEC-68 §2.3) ───────────────────────────────

    def _on_open_source(self, file_path: str) -> None:
        """File-tree activation → read-only source view.

        No active project → no-op (a tree is only populated with a project,
        but stay defensive). The active path is resolved HERE so the file
        tree stays path-only.
        """
        if self._project_handler is None:
            return
        project_path = self._project_handler.get_active_project_path()
        if not project_path:
            return
        self._main_content.open_source(project_path, file_path)

    def _on_feed_open_source(self, project_path: str, file_path: str) -> None:
        """Feed Open action → read-only source view. The feed handler
        resolves the project path (card metadata, else its project index);
        this just forwards."""
        self._main_content.open_source(project_path, file_path)

    # ── Branch popover + checkout (SPEC-68 §2.5) ────────────────────────

    def _on_branch_clicked(self, *args) -> None:
        """Git: <branch> button clicked — list local branches in a popover.

        list_local_branches runs on a daemon thread (git subprocess, never
        the GTK thread); the result marshals back through GLib.idle_add and
        is DISCARDED unless the project path is still the active one (same
        staleness discipline as _on_branch_result).
        """
        if self._project_handler is None:
            return
        path = self._project_handler.get_active_project_path()
        if not path:
            return
        t = threading.Thread(
            target=self._branch_list_worker, args=(path,), daemon=True)
        t.start()

    def _branch_list_worker(self, path: str) -> None:
        """Background worker: list_local_branches for the CAPTURED path,
        then idle_add the result to the main thread."""
        try:
            from utils.git_ops import list_local_branches
            result = list_local_branches(path)
        except Exception as e:
            from utils.git_ops import GitResult
            result = GitResult(success=False, stdout="", error=str(e), sha=None)
        GLib.idle_add(lambda: self._on_branch_list_result(path, result))

    def _on_branch_list_result(self, path: str, result) -> None:
        """GTK thread: build the branch popover IF the project is unchanged.

        A stale list (project switched/closed while git ran) is dropped —
        it would otherwise offer branches belonging to another repo.
        """
        if self._project_handler is None:
            return
        if self._project_handler.get_active_project_path() != path:
            return
        if not result.success:
            self._on_command_text("", f"git: {result.error}")
            return

        # One popover, parented to the CURRENT bar's branch button. A
        # second click closes the previous popover (popover takeover).
        if self._branch_popover is not None:
            try:
                self._branch_popover.popdown()
            except Exception:
                pass
            self._branch_popover = None

        names = [
            line.strip() for line in (result.stdout or "").splitlines()
            if line.strip()
        ]
        branch_names = [n for n in names if n != "(detached HEAD)"]

        popover = Gtk.Popover()
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        list_box.set_margin_top(6)
        list_box.set_margin_bottom(6)
        list_box.set_margin_start(6)
        list_box.set_margin_end(6)
        if not branch_names:
            hint = Gtk.Label(label="(no local branches)")
            hint.add_css_class("dim-label")
            list_box.append(hint)
        else:
            for name in branch_names:
                item = Gtk.Button(label=name)
                item.set_has_frame(False)
                item.connect("clicked", self._on_branch_item_clicked, name)
                list_box.append(item)
        popover.set_child(list_box)
        parent = self._main_content.branch_button()
        if parent is not None:
            popover.set_parent(parent)
        else:
            popover.set_parent(self)
        popover.set_position(Gtk.PositionType.BOTTOM)
        self._branch_popover = popover
        popover.present()

    def _on_branch_item_clicked(self, _button, branch_name: str) -> None:
        """Branch name clicked in the popover — checkout off the main thread.

        The project path is captured NOW and re-verified on the main thread
        in the result callback (the _on_branch_result precedent): a popover
        left open across a project switch must never check out into the
        OLD repo. `self._checkout_request_token` invalidates any in-flight
        checkout when the result lands stale.
        """
        if self._project_handler is None:
            return
        path = self._project_handler.get_active_project_path()
        if not path:
            return
        self._checkout_request_token += 1
        token = self._checkout_request_token
        t = threading.Thread(
            target=self._checkout_branch_worker,
            args=(token, path, branch_name),
            daemon=True,
        )
        t.start()

    def _checkout_branch_worker(self, token: int, path: str, branch_name: str) -> None:
        """Background worker: checkout_branch for the CAPTURED path, then
        idle_add the result."""
        try:
            from utils.git_ops import checkout_branch
            result = checkout_branch(path, branch_name)
        except Exception as e:
            from utils.git_ops import GitResult
            result = GitResult(success=False, stdout="", error=str(e), sha=None)
        GLib.idle_add(lambda: self._on_checkout_result(token, path, branch_name, result))

    def _on_checkout_result(self, token: int, path: str,
                            branch_name: str, result) -> None:
        """GTK thread: apply a checkout result IF still current.

        Monotonic-token + active-identity checks BEFORE any state changes
        (the _on_branch_result precedent): a stale click after a project
        switch must not refresh the new project's bar as if it had checked
        out into the old repo.
        """
        if token != self._checkout_request_token:
            return
        if self._project_handler is None:
            return
        current_path = self._project_handler.get_active_project_path()
        if current_path != path:
            return

        if not result.success:
            self._on_command_text("", f"git: {result.error}")
            return

        # Success — drop the popover, refresh the bar via the existing
        # path-keyed branch refresh.
        if self._branch_popover is not None:
            try:
                self._branch_popover.popdown()
            except Exception:
                pass
            self._branch_popover = None

        project_name = self._project_handler.get_active_project_name()
        try:
            members = self._project_handler.get_project_members(project_name)
        except Exception:
            members = []
        self._schedule_branch_refresh(
            project_name, len(members),
            self._project_handler.get_solo_target(project_name),
            None,
        )

    # ── Push (SPEC-68 §2.5) ─────────────────────────────────────────────

    def _push_branch_for(self, path: str):
        """Decision logic for push, GTK-free and dialog-free (R-68-8).

        Resolves the current branch and refuses detached/failed HEAD.
        Returns (current_branch, None) when push may proceed, or
        (None, error_text) when it must abort. get_branch is subprocess
        work but cheap and idempotent; the CALLER still runs the actual
        push on a worker thread. Test seam: fake get_branch/push in
        utils.git_ops to drive this without GTK.
        """
        try:
            from utils.git_ops import get_branch
            result = get_branch(path)
        except Exception as e:
            return None, str(e)
        if not result.success:
            return None, result.error or "could not resolve current branch"
        current = (result.stdout or "").strip()
        if not current or current == "(detached HEAD)":
            return None, "cannot push: HEAD is detached"
        return current, None

    def _on_push_clicked(self, *args) -> None:
        """Push button clicked — confirm dialog, mirroring
        _on_stop_all_clicked's dialog/lifetime pattern exactly (one-shot
        _dispatched guard, ref kept on self, present() to come forward).
        """
        if self._project_handler is None:
            return
        path = self._project_handler.get_active_project_path()
        if not path:
            return

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text="Push to origin?",
            secondary_text=(
                "Pushes the current branch's committed HEAD to origin. "
                "Nothing is staged or committed by this action."
            ),
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Push", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        _dispatched = [False]

        def _on_response(_dialog, response):
            if _dispatched[0]:
                return
            _dispatched[0] = True
            try:
                if response == Gtk.ResponseType.OK:
                    # Re-resolve the path at confirm time: the user may
                    # have switched projects while the dialog sat open.
                    confirm_path = self._project_handler.get_active_project_path() \
                        if self._project_handler else None
                    if confirm_path:
                        self._start_push(confirm_path)
            finally:
                self._push_dialog = None
                _dialog.close()

        dialog.connect("response", _on_response)
        self._push_dialog = dialog
        dialog.present()

    def _start_push(self, path: str) -> None:
        """Resolve the branch, then run push(path, "origin", branch) on a
        worker thread. NEVER calls push on the main thread; a detached or
        failed branch aborts with the error text and push is not called."""
        current, error = self._push_branch_for(path)
        if current is None:
            # R-68-8: detached or failed get_branch → surface WHY, never push.
            self._on_command_text("", f"git: {error}")
            return
        t = threading.Thread(
            target=self._push_worker, args=(path, current), daemon=True)
        t.start()

    def _push_worker(self, path: str, current: str) -> None:
        """Background worker: push(path, remote="origin", branch=current),
        then idle_add the result. push NEVER runs on the main thread."""
        try:
            from utils.git_ops import push
            result = push(path, remote="origin", branch=current)
        except Exception as e:
            from utils.git_ops import GitResult
            result = GitResult(success=False, stdout="", error=str(e), sha=None)
        GLib.idle_add(lambda: self._on_push_result(path, current, result))

    def _on_push_result(self, path: str, current: str, result) -> None:
        """GTK thread: surface the push outcome. The path/branch are the
        CAPTURED pair the worker pushed — no staleness check on purpose:
        the push already happened, so the status must report it even if
        the user has since switched projects."""
        if result.success:
            self._on_command_text("", f"Pushed to origin/{current}")
        else:
            self._on_command_text("", f"git: {result.error}")

    def _on_project_created_system_bubble(self, name: str, path: str) -> None:
        """Render the project-created System bubble (composition-root side).

        SOR §2.7: fired by ProjectHandler.set_on_project_created AFTER
        open_project completes (dispatched via the handler's GLib.idle_add).
        This method defers its widget work through GLib.idle_add so the
        project tab exists before the callback body resolves the chat box.
        Create-only — never fires for open_project of an existing project.
        """
        def _deferred():
            session_key = f"project:{name}"
            try:
                # Outer catch-all: any unguarded operation in the deferred
                # body (tab creation, chat box lookup, scroll) must not
                # escape to the GTK main loop unlogged.
                chat_box = self._main_content.get_chat_box_for_session(session_key)
                if chat_box is None:
                    self._main_content.create_chat_tab(session_key, "System")
                    chat_box = self._main_content.get_chat_box_for_session(session_key)
                if chat_box is None:
                    return False  # chat box unavailable — no-op safely
                text = (
                    f"New project '{name}' created. Add the Supervisor agent from the "
                    f"Agents tab (click the +), then send it a message like "
                    f"'I'm ready' to begin onboarding."
                )
                bubble = None
                try:
                    bubble = self._chat_render_handler.render_sync(
                        "System", text, session_key, tab_key=session_key
                    )
                    if bubble is not None:
                        chat_box.append(bubble)
                except Exception:
                    logger.exception(
                        "Failed to render project-created System bubble for %s", session_key
                    )
            except Exception:
                logger.exception(
                    "Failed to process project-created System bubble for %s", session_key
                )
            return False  # don't repeat
        GLib.idle_add(_deferred)

    def _on_agent_cycle_clicked(self, current_solo):
        """Cycle agent label: ALL(None) -> member[0] -> ... -> member[N-1] -> ALL(None)."""
        project_name = self._project_handler.get_active_project_name() \
            if self._project_handler else None
        if not project_name:
            return
        members = self._project_handler.get_project_members(project_name)
        if not members:
            return
        if current_solo is None or current_solo not in members:
            next_solo = members[0]
        else:
            idx = members.index(current_solo)
            next_solo = members[idx + 1] if idx < len(members) - 1 else None
        self._project_handler.set_solo_target(project_name, next_solo)
        # set_solo_target fires _on_solo_target_changed -> bar refreshes.

    def _on_autoaccept_cycle_clicked(self, current_level):
        """Cycle auto-accept (file changes): off -> diffs -> files -> all -> off.

        Round 3 BUG #4: this does NOT optimistically rebuild the bar before
        confirmation. set_auto_accept_level() shows the warning gate on enable
        and only commits on confirm; the bar refresh happens in the
        on_auto_accept_level_changed callback AFTER _commit_auto_accept_level.
        """
        project_name = self._project_handler.get_active_project_name() \
            if self._project_handler else None
        if not project_name:
            return
        cycle = {"off": "diffs", "diffs": "files", "files": "all", "all": "off"}
        next_level = cycle.get(current_level, "off")
        if self._feed_handler is not None:
            self._feed_handler.set_auto_accept_level(next_level)
        # No bar rebuild here — the confirmation callback handles it (BUG #4).

    def _on_solo_target_changed(self, project_name: str):
        """ProjectHandler fired after a solo-target change.

        Round 3 BUG #3: guard against a stale/non-active project name. The
        ProjectHandler implementation validates the project exists; this window
        guard additionally enforces that it is the ACTIVE project so a stale
        right-click selection cannot rebuild the bar for a closed project.
        """
        if not project_name or self._project_handler is None:
            return
        if self._project_handler.get_active_project_name() != project_name:
            return  # stale/non-active project — ignore (BUG #3)
        members = self._project_handler.get_project_members(project_name)
        self._on_feed_bar_update(
            project_name,
            len(members),
            solo_target=self._project_handler.get_solo_target(project_name),
        )
        # SPEC-68 §2.2: a Chat: click persists before close. Same gather
        # helper as the close path, so the two writers cannot diverge.
        self._save_ui_state_safely()

    def _refresh_settings_bar_for_active(self, auto_accept_level=None):
        """Helper: rebuild the settings bar for the currently active project.

        Used by the on_auto_accept_level_changed callback (Round 3 BUG #4) so
        the bar reflects the new auto-accept level only AFTER async confirmation
        has committed it.
        """
        project_name = self._project_handler.get_active_project_name() \
            if self._project_handler else None
        if not project_name:
            self._on_feed_bar_update("", 0, auto_accept_level=auto_accept_level)
            return
        members = self._project_handler.get_project_members(project_name)
        self._on_feed_bar_update(
            project_name,
            len(members),
            solo_target=self._project_handler.get_solo_target(project_name),
            auto_accept_level=auto_accept_level,
        )

    def _on_auto_accept_level_changed(self, level: str):
        """Callback fired by FeedHandler after an auto-accept level COMMITS.

        Delegates to _refresh_settings_bar_for_active so the bar shows the
        newly confirmed level (Round 3 BUG #4).
        """
        self._refresh_settings_bar_for_active(level)

    def _on_providers_changed(self) -> None:
        """SPEC-01: a provider save landed — refresh cached runtime provider config.

        Fired via wire_settings_handler's on_providers_changed closure after a
        SettingsHandler.add_or_update/remove. Guarded: Settings can save before the
        runtime handler is constructed (first-run wizard ordering).
        """
        arh = getattr(self, "_agent_runtime_handler", None)
        if arh is not None:
            arh.refresh_provider_config()
            # SPEC-62 item 7: a provider save can change which agent defs are
            # valid (fresh-install seeding order) and must re-render the
            # rows. Lightweight registry refresh — no MCP teardown (see
            # AgentRuntimeHandler.refresh_agent_registry).
            refresh_registry = getattr(arh, "refresh_agent_registry", None)
            if callable(refresh_registry):
                refresh_registry()
            self._sync_special_agent_consumers()

    def _sync_special_agent_consumers(self) -> None:
        """Keep LeftPanel and CommandHandler special-agent maps synchronized with ARH."""
        arh = getattr(self, "_agent_runtime_handler", None)
        if arh is None:
            return
        left_panel = getattr(self, "_left_panel", None)
        set_lp = getattr(left_panel, "set_special_agents", None)
        if callable(set_lp):
            set_lp(arh)
        cmd_handler = getattr(self, "_command_handler", None)
        set_ch = getattr(cmd_handler, "set_special_agents", None)
        if callable(set_ch):
            agents = arh.get_special_agents() if hasattr(arh, "get_special_agents") else None
            if isinstance(agents, dict):
                set_ch(agents)

    # ── Auto-Accept warning dialog (Phase 5) ───────────────────────────────

    def _show_auto_accept_warning(
        self,
        agent_name: str,
        on_confirm: Callable,
        on_cancel: Callable,
    ) -> None:
        """
        Show a warning dialog when the user toggles auto-accept ON.

        Explains that auto-accept will automatically approve all future
        file-change cards from the named agent. User can confirm or cancel.
        If canceled, the toggle snaps back to OFF. (Phase 5)

        Args:
            agent_name: Human-readable agent name for the dialog message.
            on_confirm: Callback to invoke if user clicks "Turn On".
            on_cancel: Callback to invoke if user clicks "Cancel".
        """
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        # FIX: GTK4 MessageDialog uses `secondary_text=` constructor kwarg.
        # GTK3's `format_secondary_text` method does not exist in GTK4.
        # (Pattern matches ui/views/chat_input_toolbar.py:336.)
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Enable Auto-Accept for {agent_name}?",
            secondary_text=(
                f"All future file-change cards from {agent_name} will be "
                f"automatically accepted without review. This cannot be "
                f"undone for cards already accepted."
            ),
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Turn On", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        # Bug A fix: one-shot dispatch guard. `dialog.close()` below triggers a
        # second `response` emission with DELETE_EVENT; without this guard the
        # cancel branch would fire after the confirm branch, subverting the
        # user's consent (state persisted ON while toggle flipped back OFF).
        # See .crabcakes/coder-bugs.md (auto-accept response cascade).
        _dispatched = [False]

        def _on_response(dialog, response):
            if _dispatched[0]:
                return
            _dispatched[0] = True
            if response == Gtk.ResponseType.OK:
                on_confirm()
            else:
                on_cancel()
            dialog.close()

        dialog.connect("response", _on_response)
        dialog.show()

    def _show_auto_accept_warning_v2(
        self,
        category: str,
        agent_name: str,
        on_confirm: Callable,
        on_cancel: Callable,
    ) -> None:
        """V2 warning dialog for per-type auto-accept activation. (Phase 6 / §2.6)

        Per SPEC-AUTO-ACCEPT-GRANULAR-1 §2.6 (BUG #6 fix): the v2 callback
        signature is (category, agent_name, on_confirm, on_cancel). The
        category drives the dialog title/body copy; agent_name is the
        human-readable name of the agent the auto-accept applies to.

        Args:
            category: One of "diffs" | "files" | "exec". Drives the
                title/body copy via the dicts below. Unknown categories
                fall back to a generic title/body so future categories
                don't break the dialog.
            agent_name: Human-readable agent identifier (resolved by
                FeedHandler._resolve_agent_name_for_dialog). Inserted
                into the body to give the user context on what they
                are enabling auto-accept FOR.
            on_confirm: Called if user clicks "Turn On".
            on_cancel: Called if user clicks "Cancel" or dismisses the
                dialog.

        Dialog infrastructure mirrors _show_auto_accept_warning (Phase 5):
        Gtk4 MessageDialog with WARNING type, OK/CANCEL buttons, default
        response CANCEL, _dispatched=[False] guard against double-emission
        on close, dialog.connect("response", _on_response), dialog.show().

        Why this method coexists with the legacy _show_auto_accept_warning:
        FeedHandler.set_show_auto_accept_warning accepts both 3-arg and
        4-arg callbacks. Phase 4 wired the legacy 3-arg lambda; Phase 6
        rewires it to this 4-arg method. Tests in
        tests/test_window_auto_accept_warning.py bind the legacy method
        directly via MainWindow._show_auto_accept_warning(self, ...) and
        continue to work without modification.
        """
        titles = {
            "diffs": "Auto-accept diffs?",
            "files": "Auto-accept file changes?",
            "exec":  "Auto-approve exec commands?",
        }
        bodies = {
            "diffs": (
                f"{agent_name} will silently auto-accept every diff it "
                f"writes. You will not see the diff before it is committed."
            ),
            "files": (
                f"{agent_name} will silently auto-accept every "
                f"file_created/file_modified/file_deleted card it produces. "
                f"You will not see the change before it is committed."
            ),
            "exec": (
                f"{agent_name} will silently auto-approve every shell "
                f"command it runs. This includes rm, git push, network "
                f"calls, anything. There is no undo."
            ),
        }
        title = titles.get(category, "Enable auto-accept?")
        body = bodies.get(category, f"Enable auto-accept for {category}?")

        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=title,
            secondary_text=body,
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Turn On", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        # Same one-shot guard as _show_auto_accept_warning (Bug A fix).
        _dispatched = [False]

        def _on_response(dialog, response):
            if _dispatched[0]:
                return
            _dispatched[0] = True
            if response == Gtk.ResponseType.OK:
                on_confirm()
            else:
                on_cancel()
            dialog.close()

        dialog.connect("response", _on_response)
        dialog.show()

    # ── Agent-edit drawer (slide-down) ─────────────────────────────────────

    # ── Agent-edit drawer (row-owned in the left panel) ────────────────────

    def _build_agent_form(self, name: str | None = None):
        """Factory the left panel calls to build a fresh agent form.

        ``name`` is a string for edit mode and None for create mode. The
        returned AgentBuilderWidget is parented by the left panel INTO the
        clicked row's own container (file-tree drawer shape), so the drawer
        slides down under the row rather than over the chat pane. A fresh
        widget is built on every open — forms are never reused across agents.
        """
        from ui.views.agent_builder import AgentBuilderWidget

        if name:
            agent_def = self._agent_builder_handler.load_for_edit(name)
            if agent_def is None:
                # SPEC-62 item 9 → fix-round item C (ruling R1): the toast
                # channel is dead app-wide — render_sync ALWAYS returns None
                # (chat_render_handler.py:841-842), so _on_command_text's
                # append branch never fires. A _on_command_text call here was
                # REVERTED; the loud-failure AC is amended to "no regression;
                # channel documented as pre-broken" (post-mortem §8). Only the
                # log line remains.
                logger.warning("Agent not found for editing: %s", name)
                return None
            is_edit = True
        else:
            # New agent — use template with sensible defaults
            agent_def = self._agent_builder_handler.create_new()
            is_edit = False

        return AgentBuilderWidget(
            self._agent_builder_handler,
            agent_def=agent_def,
            is_edit=is_edit,
            on_save=lambda values: self._on_builder_save(values),
            on_cancel=lambda: self._close_agent_edit_drawer(),
            scrollable=False,
        )

    def _open_agent_builder(self, edit_name: str | None = None) -> None:
        """Open the agent-edit drawer under the agent's row in the left panel.

        Double-clicking a DIFFERENT agent while open moves the drawer to
        that row and stays open; the same agent (or Cancel / Close ✕)
        closes it. Create mode targets the Create Agent card row.
        """
        self._left_panel.open_agent_drawer(edit_name)

    def _close_agent_edit_drawer(self) -> None:
        """Hide the drawer (Cancel / Close ✕). Form is discarded."""
        self._left_panel.close_agent_drawer()

    def _on_builder_save(self, values: dict) -> None:
        """Called when the drawer's form fires save. Validation errors stay
        visible in the drawer (no dialog to dismiss)."""
        ok, errors = self._agent_builder_handler.save(values)
        if not ok:
            widget = self._left_panel.agent_drawer_widget
            if widget is not None:
                widget.show_errors(errors)
            return
        self._close_agent_edit_drawer()




