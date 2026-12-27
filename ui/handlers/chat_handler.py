# ui/handlers/chat_handler.py
# Chat handler — extracted from window.py Phase 1.
#
# Owns: message sending, project fan-out, incoming message routing, tab switching.
# Does NOT own: gateway connection lifecycle, project state, STT, prompt selection.
#
# Thread safety: the public send path may be called from background threads.
# All GTK calls (switch_to_tab, get_chat_box) MUST be dispatched via
# GLib.idle_add(). The handler receives GLib as a constructor argument for
# this purpose.
#
# If GLib is None (e.g. in tests), GTK calls are made directly — only safe
# when the caller is already on the main thread.
#
# SPEC-58 §2c: the gateway event cluster (on_chat_event, the streaming/
# final/special handlers, the assistant-text buffer and its render guard)
# is deleted. Local replies render through AgentRuntimeHandler and
# ChatRenderHandler.render_sync / render_async.

from typing import Callable

import logging
import threading

_logger = logging.getLogger(__name__)


class ChatHandler:
    """
    Handles all chat-related logic: sending, fan-out, and tab switching.

    This handler is thread-aware: its public send methods may be called
    from background threads. GTK operations are dispatched via GLib.idle_add
    when a GLib module is provided.

    Args:
        main_content:       MainContent instance — for tab ops and input access
        agent_to_project   — AgentRoutingTable — ProjectHandler writes, ChatHandler reads
        projects_module:    utils.projects module — for load_members()
        GLib_module:        gi.repository.GLib or None — for thread-safe GTK calls
    """

    def __init__(
        self,
        main_content,      # MainContent
        agent_to_project,  # AgentRoutingTable — ProjectHandler writes, ChatHandler reads
        projects_module,   # module — utils.projects
        GLib_module=None,  # gi.repository.GLib or None
    ):
        self._mc = main_content
        # agent_to_project is an AgentRoutingTable — ProjectHandler writes, ChatHandler reads
        self._agent_to_project = agent_to_project
        self._projects = projects_module
        self._GLib = GLib_module
        self._project_handler = None   # injected via set_project_handler()
        self._chat_render_handler = None  # injected via set_chat_render_handler()
        self._command_handler = None     # injected via set_command_handler() — for slash commands
        self._pending_req_id: str | None = None  # tracks last sent req_id for res correlation
        self._on_agent_response: Callable[[str, str, str | None], None] | None = None  # agent response hook (Phase 6.2)
        self._on_res_confirmed: Callable[[str], None] | None = None  # pre-flight confirm via res
        self._agent_runtime_handler = None  # injected via set_agent_runtime_handler()
        self._agent_mgr = None  # injected via set_agent_manager() after gateway connect
        # SPEC-66 §2.8: cancel sink for /stop (window wires it to
        # AgentRuntimeHandler.cancel_agent). None = stop is not wired.
        self._on_cancel_session: Callable[[str], None] | None = None

    def set_chat_render_handler(self, handler):
        """"Inject ChatRenderHandler. Called by window.py._build()."""
        self._chat_render_handler = handler

    def set_agent_runtime_handler(self, handler):
        """"Inject AgentRuntimeHandler. Called by window.py._build()."""
        self._agent_runtime_handler = handler

    # ── Public API ───────────────────────────────────────────────────────────

    def set_on_agent_response(self, cb: Callable[[str, str, str | None], None]) -> None:
        """Set callback for agent response command parsing hook (Phase 6.2).

        Called after an agent's final response is rendered, with the agent's
        session key, full response text, and active project name.
        """
        self._on_agent_response = cb

    def set_on_res_confirmed(self, cb):
        """Set callback for pre-flight res confirmation: cb(session_key)."""
        self._on_res_confirmed = cb

    def on_res_confirmed(self, session_key: str):
        """Handle gateway res — notify ActivityHandler to end pre-flight."""
        if not session_key:
            return
        if self._on_res_confirmed is not None:
            self._on_res_confirmed(session_key)

    def set_project_handler(self, handler):
        """Inject ProjectHandler. Called by window.py._build()."""
        self._project_handler = handler

    def set_command_handler(self, handler):
        """Inject CommandHandler. Called by window.py._build()."""
        self._command_handler = handler

    def set_agent_manager(self, agent_mgr) -> None:
        """Inject the live AgentManager after gateway connect. Called by window.py."""
        self._agent_mgr = agent_mgr

    def set_on_cancel_session(self, cb: Callable[[str], None]) -> None:
        """/stop sink: cb(session_key) cancels that agent (SPEC-66 §2.8).

        Wired by window.py to AgentRuntimeHandler.cancel_agent. Handlers never
        import each other, so the cancel reaches the runtime through this seam.
        """
        self._on_cancel_session = cb

    def send_text_for_surface(self, display_key: str, text: str) -> None:
        """SPEC-71 §2.3: typed-send pipeline for a surface's display key.

        Mirrors on_send's routing (command check → @mention → normal
        project/agent routing) without the input buffer or current-tab
        lookup. Canvas/welcome display keys refuse (mirrors :231).
        """
        session_key = display_key
        # SPEC-71 LOW#7: non-str / empty keys refuse (a non-str stamp
        # reaching here would crash .startswith below).
        if not isinstance(session_key, str) or not session_key:
            return
        if session_key.startswith(("canvas:", "welcome:")):
            return
        text = (text or "").strip()
        if not text:
            return
        if self._command_handler is not None:
            result = self._command_handler.process_input(session_key, text)
            if getattr(result, "handled", False):
                if getattr(result, "cancel_session_key", None):
                    cb = getattr(self, "_on_cancel_session", None)
                    if cb is not None:
                        cb(result.cancel_session_key)
                    return
                if getattr(result, "forward_to", None) and getattr(
                        result, "forward_text", None):
                    self._send_local(result.forward_to, result.forward_text,
                                     reply_target=result.forward_to)
                    return
                if getattr(result, "broadcast_targets", None) and getattr(
                        result, "forward_text", None):
                    for target in result.broadcast_targets:
                        self._send_local(target, result.forward_text)
                    return
                return
        if session_key.startswith("project:") and self._command_handler is not None:
            from models.command import MentionResolution
            resolution = self._command_handler.resolve_inline_mention(
                text, session_key)
            if resolution.error:
                return
            elif resolution.target_session_key:
                self._send_local(resolution.target_session_key,
                                 resolution.clean_text)
                return
            elif resolution.is_broadcast:
                for target in resolution.broadcast_targets:
                    self._send_local(target, resolution.clean_text)
                return
        if session_key.startswith("project:"):
            # SPEC-71 HIGH#1: the SAME resolver+deliver machinery as
            # on_send (solo narrow, resolve_room_addressee worker,
            # SPEC-53 fallback, record_room_line PMs, mark_room_turn,
            # reply_target=f"project:{name}"). No echo bubble — delivery
            # is silent (spec §2.3 owns this).
            self._deliver_room_text(display_key.split(":", 1)[1], text)
            return
        # SPEC-71 MEDIUM#5: mirror on_send's special-agent reply-target
        # rule (:418-422) — private-tab send stays private; no tab → None
        # (R7). Tolerates _mc=None (partially-wired handlers).
        reply_target = None
        arh = self._agent_runtime_handler
        if arh is not None and session_key in arh.get_special_agents():
            mc = getattr(self, "_mc", None)
            if mc is not None and mc.get_chat_box_for_session(session_key) is not None:
                reply_target = session_key
        self._send_local(session_key, text, reply_target=reply_target)

    def _send_local(self, session_key: str, text: str,
                    reply_target: str | None = None) -> None:
        """Single local send entry point - ALL send sites route through here.

        FIX 7 (SPEC-05 SP2 audit BUG #7): ONE None-guard instead of eight
        scattered ones. If the AgentRuntimeHandler is not wired yet (early
        startup, partial construction), the send is dropped with a WARNING
        instead of raising AttributeError from inside a GTK callback.

        SPEC-12 (B1): reply_target threads through to the runtime's
        turn-scoped slot (R5 REV 3) — None (the default) leaves the routing
        to R7, exactly like the pre-SP4 callers.

        SPEC-58 r4 Finding 2: the receiver raises RuntimeError when no
        provider/API key is configured — inside a GTK callback that meant a
        crashed callback and a silently vanished message (the "You" bubble
        is already rendered by the time _dispatch calls this). Same
        try/except idiom as review_handler._send_isolated: log the warning,
        then surface the error through the existing "System" bubble path so
        the user sees WHY the send failed instead of the message dropping.
        """
        if self._agent_runtime_handler is None:
            _logger.warning(
                "[chat] Send dropped for %r - AgentRuntimeHandler not wired yet",
                session_key,
            )
            return
        # Local path only (SPEC-05 R1); the receiver no-ops with a warning
        # for unregistered/remote keys.
        try:
            self._agent_runtime_handler.send_to_special_agent(
                session_key, text, reply_target=reply_target)
        except Exception as exc:
            _logger.warning(
                "[chat] Send failed for %r: %s", session_key, exc)
            self._show_send_error(session_key, exc)

    def _show_send_error(self, session_key: str, exc: Exception) -> None:
        """SPEC-58 r4 Finding 2: surface a failed send in the chat.

        Renders through the same "System" bubble mechanism the send path
        already uses. The render key is the CURRENTLY VISIBLE tab's key —
        read at callback run time (the user can switch tabs between the
        _dispatch and this call), falling back to the send target when no
        tab is focused. Debugger BUG#1 (SPEC-58 r4, adjudicated): rendering
        with the AGENT target key orphaned the surface under a tab that
        does not exist on project-tab sends — invisible failure, and the
        mount-miss counter then evicted it at the cap (the 3rd miss).

        R1 contract (render_sync returns None ALWAYS — the surface owns
        the widget tree, chat_render_handler.py :849-851): there is NO
        bubble to append; the render call alone IS the surface. The
        former `if bubble is not None: chat_box.append(bubble)` block was
        dead in production. Best-effort: problems are logged, never
        raised (this runs inside a GTK callback).
        """
        try:
            if self._chat_render_handler is None:
                return
            current_key = self._mc.get_current_session_key()
            self._chat_render_handler.render_sync(
                "System",
                f"Send failed: {exc}",
                current_key or session_key,
            )
        except Exception:
            _logger.exception(
                "[chat] Could not surface the send failure for %r", session_key)

    def _resolve_room_fallback(self, members, roster):
        """Resolve fallback targets per the `jev_room_fallback` setting.

        SPEC-53 §2: when the room resolver returns [] (JEV failed / empty /
        unknown) or an all-invalid selection, the delivery routes through this
        fallback instead of broadcasting. Values: "supervisor" (default) |
        "all" | "drop". A missing or invalid setting behaves as "supervisor".

        Returns a ``(targets, note_suffix)`` tuple where ``targets`` is an
        ordered, deduplicated list of session keys to wake (preserving member
        order) and ``note_suffix`` is the human-readable tail of the visible
        ``[room] JEV offline — ...`` note line.
        """
        from agent.config import get_agent_setting
        setting = get_agent_setting("jev_room_fallback", "supervisor")
        if setting == "drop":
            return [], "message not routed"
        if setting == "all":
            return list(members), "broadcast to all (fallback)"
        # "supervisor" (or any missing/unknown value): route to the Supervisor
        # member if present in the project roster; otherwise fall through to
        # the historical "all" broadcast.
        for member, name in roster:
            if name.lower() == "supervisor":
                return [member], f"routed to {name}"
        return list(members), "broadcast to all (fallback)"

    def on_send_clicked(self, _btn=None):
        """GTK signal handler for the Send button. Delegates to on_send."""
        self.on_send()

    def on_send(self):
        """
        Read input text, display it in the current tab, send it to the gateway.

        If the current tab is a project tab ("project:<name>"), fan-out to all
        project members. Otherwise send directly to the single agent session.

        If input starts with the command prefix and CommandHandler is wired, the
        command is parsed and executed — gateway send is skipped.
        """
        session_key = self._mc.get_current_session_key()
        if session_key is None:
            return
        # Canvas/Welcome tabs display a document. They are not a conversation,
        # so a send must not leave this buffer or route the text anywhere.
        if isinstance(session_key, str) and session_key.startswith(("canvas:", "welcome:")):
            return

        buf = self._mc.user_input.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        if not text:
            return

        # ── Command handler check (must run before special-agent and gateway
        #    branches so slash commands like /clear work in ALL tabs) ────────
        if self._command_handler is not None:
            result = self._command_handler.process_input(session_key, text)
            if result.handled:
                buf.set_text("")
                # SPEC-66 §2.8: /stop must CANCEL, not forward a "stop" string
                # as chat text. Fire the wired sink and stop here — no
                # _send_local, no forward path.
                if result.cancel_session_key:
                    cb = getattr(self, "_on_cancel_session", None)
                    if cb is not None:
                        # The wired path: cancel, and let the existing
                        # command-text path show result.response_text (no
                        # second render here — that would double the bubble).
                        cb(result.cancel_session_key)
                        return

                    # Unwired: say so, and never forward a bare "stop".
                    def _show_stop_text():
                        try:
                            if self._chat_render_handler is not None:
                                self._chat_render_handler.render_sync(
                                    "System", "Stop is not wired.", session_key,
                                )
                        except Exception:
                            _logger.exception(
                                "[chat] Could not show the stop result for %r",
                                session_key,
                            )
                    self._dispatch(_show_stop_text)
                    return
                # Forward-to commands: show echo and route via gateway
                if result.forward_to and result.forward_text:
                    target = result.forward_to
                    forward_text = result.forward_text  # SP4a-audit BUG#3: capture with target
                    agent_name = target.split("/")[-1]
                    echo_text = f"→ @{agent_name}: {forward_text}"

                    def _show_echo_and_forward():
                        chat_box = self._mc.get_chat_box()
                        if chat_box is not None:
                            if self._chat_render_handler is not None:
                                def _on_bubble(bubble):
                                    if bubble is not None:
                                        chat_box.append(bubble)
                                self._chat_render_handler.render_async(
                                    "You", echo_text, session_key,
                                    on_bubble_ready=_on_bubble,
                                    agent_name="You",
                                    mount_key=result.forward_to,
                                )
                        # SPEC-12 §2f (BUG#2/#11/#14): /ask opens a
                        # PRIVATE (agent-keyed) tab and route THIS send's reply
                        # there. Idempotent: an existing tab is focused, not
                        # recreated.
                        if self._agent_runtime_handler is None:
                            # SP4a-audit BUG#2: ARH unwired — avoid an
                            # AttributeError; _send_local still DROPS the send
                            # with its standard warning (the fallback does not
                            # rescue delivery).
                            self._send_local(target, forward_text)
                            return
                        if self._mc.get_chat_box_for_session(target) is None:
                            # BUG#20c: "agent:coder" has no "/", split(...,1)
                            # still yields the whole string — strip the
                            # "agent:" prefix for a clean tab label.
                            label = target.split(":", 1)[-1]
                            self._mc.create_chat_tab(target, label)
                        # SPEC-58 r4 Finding 2 (audit BUG#1): delegate the
                        # send through _send_local — the receiver raises
                        # RuntimeError (no provider/API key) and this runs in
                        # a dispatched GTK callback; the guarded path logs and
                        # surfaces the failure instead of killing the callback
                        # after the echo bubble rendered.
                        self._send_local(target, forward_text, reply_target=target)
                    self._dispatch(_show_echo_and_forward)
                elif result.broadcast_targets and result.forward_text:
                    # BUG #4 fix: fan-out @ broadcast to all project members
                    echo_text = f"→ @all: {result.forward_text}"
                    def _show_broadcast_and_forward():
                        chat_box = self._mc.get_chat_box()
                        if chat_box is not None:
                            if self._chat_render_handler is not None:
                                def _on_bubble(bubble):
                                    if bubble is not None:
                                        chat_box.append(bubble)
                                self._chat_render_handler.render_async(
                                    "You", echo_text, session_key,
                                    on_bubble_ready=_on_bubble,
                                    agent_name="You",
                                    mount_key=session_key,
                                )
                        for target in result.broadcast_targets:
                            # Local path only (SPEC-05 R1); receiver no-ops for
                            # unregistered/remote keys.
                            self._send_local(target, result.forward_text)
                    self._dispatch(_show_broadcast_and_forward)
                # Note: response_text is handled by CommandHandler._dispatch_result()
                # via on_display_text callback. No need to render it here.
                # (Previous elif block caused double-bubble bug — both paths fired.)
                return
            # Not a command (handled=False) — fall through to special-agent / gateway

        # ── Special agent check (Phase 1.4) ─────────────────────────────────────
        if (self._agent_runtime_handler is not None
                and session_key in self._agent_runtime_handler.get_special_agents()):
            # BUG#19: typing in an open private (agent-keyed) tab stays
            # private; a project-tab special-agent send (no direct tab) passes
            # None so the reply routes to the project (R7).
            reply_target = (
                session_key
                if self._mc.get_chat_box_for_session(session_key) is not None
                else None
            )

            def _show_and_route_to_agent():
                chat_box = self._mc.get_chat_box()
                if chat_box is not None:
                    if self._chat_render_handler is not None:
                        def _on_bubble(bubble):
                            if bubble is not None:
                                chat_box.append(bubble)
                        self._chat_render_handler.render_async(
                            "You", text, session_key,
                            on_bubble_ready=_on_bubble,
                            agent_name="You",
                            mount_key=session_key,
                        )
                self._send_local(session_key, text, reply_target=reply_target)
            self._dispatch(_show_and_route_to_agent)
            buf.set_text("")
            return

        # ── (SPEC-05 R6): gateway-availability guard removed — the local
        # runtime path is always "connected"; the receiver handles
        # agent-not-found itself.

        # ── Inline @mention routing (project tabs only) ─────────────────────
        # After command handler returned handled=False, check for @mentions in
        # plain text. Only applies to project tabs — non-project tabs skip this.
        if session_key.startswith("project:") and self._command_handler is not None:
            from models.command import MentionResolution
            resolution = self._command_handler.resolve_inline_mention(text, session_key)
            if resolution.error:
                # Show error as chat text
                buf.set_text("")
                def _show_error():
                    chat_box = self._mc.get_chat_box()
                    if chat_box is not None and self._chat_render_handler is not None:
                        bubble = self._chat_render_handler.render_sync("System", resolution.error, session_key)
                        if bubble is not None:
                            chat_box.append(bubble)
                self._dispatch(_show_error)
                return
            elif resolution.target_session_key:
                # Solo send to one agent
                buf.set_text("")
                forward_text = resolution.clean_text
                agent_name = resolution.target_session_key.split("/")[-1]
                echo_text = f"\u2192 @{agent_name}: {forward_text}" if forward_text else f"\u2192 @{agent_name}"
                def _show_and_route_solo():
                    chat_box = self._mc.get_chat_box()
                    if chat_box is not None:
                        if self._chat_render_handler is not None:
                            def _on_bubble(bubble):
                                if bubble is not None:
                                    chat_box.append(bubble)
                            self._chat_render_handler.render_async(
                                "You", echo_text, session_key,
                                on_bubble_ready=_on_bubble,
                                agent_name="You",
                                mount_key=session_key,
                            )
                    # Special agents route through AgentRuntimeHandler, not gateway
                    # (they have no gateway session; gateway would silently drop the message)
                    # Local path only (SPEC-05 R1); receiver no-ops for
                    # unregistered/remote keys.
                    self._send_local(resolution.target_session_key, forward_text)
                self._dispatch(_show_and_route_solo)
                return
            elif resolution.is_broadcast:
                # @ broadcast to all project members
                buf.set_text("")
                forward_text = resolution.clean_text
                echo_text = f"\u2192 @all: {forward_text}" if forward_text else "\u2192 @all"
                def _show_and_route_broadcast():
                    chat_box = self._mc.get_chat_box()
                    if chat_box is not None:
                        if self._chat_render_handler is not None:
                            def _on_bubble(bubble):
                                if bubble is not None:
                                    chat_box.append(bubble)
                            self._chat_render_handler.render_async(
                                "You", echo_text, session_key,
                                on_bubble_ready=_on_bubble,
                                agent_name="You",
                                mount_key=session_key,
                            )
                    for target in resolution.broadcast_targets:
                        # Local path only (SPEC-05 R1); receiver no-ops for
                        # unregistered/remote keys.
                        self._send_local(target, forward_text)
                self._dispatch(_show_and_route_broadcast)
                return
            # No @mention found in text — fall through to normal send below

        # ── Normal send (not a command) ──────────────────────────────────────────

        # Display bubble AND send message (both happen in same dispatch)
        def _show_and_send():
            chat_box = self._mc.get_chat_box()
            if chat_box is not None:
                if self._chat_render_handler is not None:
                    def _on_bubble(bubble):
                        if bubble is not None:
                            chat_box.append(bubble)
                    self._chat_render_handler.render_async(
                        "You", text, session_key,
                        on_bubble_ready=_on_bubble,
                        agent_name="You",
                        mount_key=session_key,
                    )
            if session_key.startswith("project:"):
                project_name = session_key.split(":", 1)[1]
                # SPEC-71 HIGH#1: shared resolver/deliver machinery — the
                # solo narrow, room-addressee resolution, fallback, PM
                # lines and mark_room_turn all live in _deliver_room_text
                # so on_send and send_text_for_surface cannot diverge.
                self._deliver_room_text(project_name, text)
            else:
                # Local path only (SPEC-05 R1); receiver no-ops for
                # unregistered/remote keys.
                self._send_local(session_key, text)
        self._dispatch(_show_and_send)
        buf.set_text("")

    def _deliver_room_text(self, project_name: str, text: str) -> None:
        """SPEC-71 HIGH#1: the ONE project delivery path, shared by
        on_send's normal-send branch and send_text_for_surface.

        Solo DM narrow → resolve_room_addressee worker → SPEC-53
        fallback → record_room_line PMs to non-targets → mark_room_turn.
        No echo bubble here (callers own display; the surface path is
        silent by spec §2.3).
        """
        # Check for solo DM target (set by right-click → "Member name" menu)
        if self._project_handler is not None:
            solo_target = self._project_handler.get_solo_target(project_name)
        else:
            solo_target = None

        if solo_target:
            # Solo DM — send only to the selected member
            # Special agents route through AgentRuntimeHandler, not gateway
            # Local path only (SPEC-05 R1); receiver no-ops for
            # unregistered/remote keys.
            # SPEC-12 BUG#11: the solo DM narrows the SEND fan-out only —
            # the reply still renders in the project's ONE group surface.
            self._send_local(
                solo_target, text, reply_target=f"project:{project_name}")
        else:
            # Group broadcast — fan out to all members, routed by
            # resolve_room_addressee (SPEC-39 §2.4).
            if self._project_handler:
                members = self._project_handler.get_project_members(project_name)
            elif self._projects:
                members = list(self._projects.load_members(project_name))
            else:
                members = []
            # Roster: display names via the runtime handler. A member
            # with an empty name stays in `members` but is dropped from
            # the roster only (SPEC-39 §2.4 step 2).
            roster = []
            _get_name = (
                getattr(self._agent_runtime_handler, "get_agent_name_for_session", None)
                if self._agent_runtime_handler is not None else None
            )
            if _get_name is not None:
                roster = [
                    (member, name)
                    for member in members
                    if (name := _get_name(member))
                ]

            def _deliver(choice):
                arh = self._agent_runtime_handler
                # SPEC-53 Phase 2: the resolver returns a list. ['all']
                # is a genuine whole-room pick; [] or an all-invalid
                # selection triggers fallback routing per the
                # jev_room_fallback setting (supervisor | all | drop).
                # Legacy string choices remain accepted for back-compat.
                if isinstance(choice, list):
                    if choice == ["all"]:
                        targets = list(members)
                    else:
                        # Keep member order; drop anything not in the
                        # roster so the result is a deduplicated list.
                        targets = [m for m in members if m in choice]
                elif isinstance(choice, str):
                    if choice == "all":
                        targets = list(members)
                    elif choice in members:
                        targets = [choice]
                    else:
                        targets = []
                else:
                    targets = []

                note_line = None
                if not targets:
                    # JEV failed / empty / hallucinated selection →
                    # fallback routing (SPEC-53 §2).
                    targets, note_suffix = self._resolve_room_fallback(
                        members, roster)
                    note_line = f"[room] JEV offline — {note_suffix}"

                if len(targets) == len(members):
                    # Whole room (or intentionally every member): raw
                    # text to all; no [room] PM lines.
                    for member in members:
                        self._send_local(
                            member, text, reply_target=f"project:{project_name}")
                        if arh is not None and hasattr(arh, "mark_room_turn"):
                            arh.mark_room_turn(member)
                else:
                    # Addressee(s): the raw text is their user message;
                    # every other member gets the human line as a room PM.
                    for target in targets:
                        self._send_local(
                            target, text, reply_target=f"project:{project_name}")
                        if arh is not None and hasattr(arh, "mark_room_turn"):
                            arh.mark_room_turn(target)
                    if arh is not None and hasattr(arh, "record_room_line"):
                        for member in members:
                            if member not in targets:
                                arh.record_room_line(
                                    member, f"[room] PM: {text}")
                # SPEC-53 §2 visibility: when a fallback fired, emit the
                # [room] note per woken target — or to every member for
                # "drop" so the human sees the message was not routed.
                if note_line is not None and arh is not None \
                        and hasattr(arh, "record_room_line"):
                    if targets:
                        for target in targets:
                            arh.record_room_line(target, note_line)
                    else:
                        for member in members:
                            arh.record_room_line(member, note_line)

            def _resolve_and_deliver():
                # Import inside the worker so a module import never loads
                # the JEV provider config (SPEC-39 §2.4).
                from agent.llm.jev_client import resolve_room_addressee
                try:
                    choice = resolve_room_addressee(text, roster)
                except Exception as exc:
                    _logger.exception(
                        "[chat] resolve_room_addressee failed for %r "
                        "(fallback routing will apply): %r",
                        project_name, exc,
                    )
                    choice = []
                if self._GLib is not None:
                    self._GLib.idle_add(
                        lambda choice=choice: (_deliver(choice), False)[1])
                else:
                    _deliver(choice)

            if self._GLib is not None:
                threading.Thread(target=_resolve_and_deliver, daemon=True).start()
            else:
                _resolve_and_deliver()

    def switch_to_tab(self, session_key: str):
        """
        Switch the chat notebook to the tab matching session_key.
        No-op if no matching tab exists.
        """
        notebook = self._mc.notebook
        for page_idx in range(notebook.get_n_pages()):
            if self._mc._tab_sessions.get(page_idx) == session_key:
                notebook.set_current_page(page_idx)
                break

    # ── Internal ─────────────────────────────────────────────────────────────

    def _dispatch(self, fn: Callable):
        """Call fn on the GTK main thread. Direct call if GLib not available."""
        if self._GLib is not None:
            def _wrap():
                fn()
                return False  # remove idle source after one execution
            self._GLib.idle_add(_wrap)
        else:
            fn()
