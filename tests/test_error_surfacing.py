# tests/test_error_surfacing.py
# SPEC-02 Phase 1 — provider error surfacing + empty-message rollback.
#
# Covers:
#   1. AgentRuntimeHandler._do_error publishes a Project Feed card (type
#      "system", metadata kind=turn_error) for every non-stale, non-duplicate
#      turn error — with provider/model/exception_type context when the
#      runtime attached _crabcakes_context to the exception, and no card when
#      no feed handler is wired or the error is stale/duplicate.
#      Fix round (audit #2/#3): the WHOLE card block is best-effort — a
#      non-dict context attachment degrades to absent metadata (card still
#      emits) and a raising add_card is swallowed so the end-of-turn
#      lifecycle callback always fires.
#   2. AgentRuntime.cancel's dispatched message is NOT a failure (fix round,
#      audit #4): _do_error skips the turn-error card for CANCEL_MESSAGE.
#   3. AgentRuntime._run_loop's exception path rolls back trailing EMPTY
#      assistant messages (no content, no tool_calls) — up to 5, regardless
#      of which turn added them — while keeping partial-content and
#      tool-call messages, and no-ops cleanly when the conversation is gone.
#      Fix round (audit #5): comment truth pinned — the strip is
#      origin-agnostic, so a legacy trailing empty is shielded by this
#      turn's user message but DELETED when the turn dies before adding it.
#   4. End-to-end: a failed turn persists a conversation JSON whose trailing
#      message is the user message (no empty assistant entry) via
#      _terminate_turn's FAILED _auto_save.
#
# No GTK — handler logic (AgentRuntimeHandler(None, None)) and real
# AgentRuntime loops with a patched _call_llm, mirroring the patterns in
# tests/test_agent_runtime.py (TestStreaming) and tests/test_config_invalidation.py.

import json
import os
import tempfile
import unittest.mock
import uuid

import pytest

# Audit MEDIUM #4: the prose-card path constructs no widget —
# AgentRuntimeHandler(None, None) with fake runtimes (verified by the
# Debugger's headless probe). Opt out of the conftest display guard so
# the card tests run in the headless battery.
GTK_HEADLESS_SAFE = True

from agent.callbacks import OnError
from agent.runtime import CANCEL_MESSAGE, AgentRuntime, TurnStatus
from models.conversation import Message, MessageRole
from models.feed_card import FeedCardData
from ui.handlers.agent_runtime_handler import AgentRuntimeHandler
from utils.config import get_config_dir

# Captured at IMPORT time — before any fixture runs — so it reflects the
# developer's REAL config dir. Fixtures patch HOME/XDG_CONFIG_HOME later
# (conftest._isolate_config_resolution per-test, _isolated_config_home
# per-module); resolving the real dir inside a test would read the patched
# env and silently compare the sandbox against itself.
_REAL_CONFIG_DIR = os.path.realpath(get_config_dir())


def _uniq():
    return f"rt{uuid.uuid4().hex[:8]}"


def _config_dir():
    """The config dir the production write path actually consults —
    get_config_dir() prefers XDG_CONFIG_HOME over HOME, so assertions must
    read the same path the runtime wrote (not assume which env var wins)."""
    return get_config_dir()


class _MakeError(Exception):
    """Exception carrying the runtime's _crabcakes_context attachment."""

    def __init__(self, message, context=None):
        super().__init__(message)
        if context is not None:
            self._crabcakes_context = context


def _make_cfg():
    from agent.config import AgentConfig, LLMProviderConfig

    return AgentConfig(
        providers={
            "openai": LLMProviderConfig(
                name="openai",
                base_url="https://api.openai.com/v1",
                api_key="test-key",
                default_model="gpt-4o",
            )
        },
        default_provider="openai",
        default_model="openai/gpt-4o",
        max_tool_iterations=5,
        tool_timeout_seconds=30,
        auto_save_conversations=True,
    )


class _RecordingFeedHandler:
    """Test double for FeedHandler — records add_card calls."""

    def __init__(self):
        self.cards = []

    def add_card(self, card, persist=True):
        self.cards.append(card)
        return f"card-{len(self.cards)}"


class _ExplodingFeedHandler(_RecordingFeedHandler):
    """add_card raises — audit #3: emission failures must be swallowed."""

    def add_card(self, card, persist=True):
        raise RuntimeError("feed store locked (mid-shutdown)")


class _StubAgentDef:
    """Minimal SpecialAgentDef stand-in — only display_name is read."""

    def __init__(self, display_name):
        self.display_name = display_name


def _make_handler(feed_handler=None):
    """AgentRuntimeHandler constructs with None deps (headless-testable)."""
    h = AgentRuntimeHandler(main_content=None, chat_render_handler=None)
    if feed_handler is not None:
        h.set_feed_handler(feed_handler)
    return h


_fixture_config_root: str | None = (
    None  # set by _isolated_config_home; read by the isolation sentinel test
)


@pytest.fixture(scope="module", autouse=True)
def _isolated_config_home():
    """Fix round (audit #1, HIGH): redirect XDG_CONFIG_HOME to a temp dir for
    the whole module. Every _make_runtime() construction and each FAILED
    turn's _auto_save writes a
    conversation JSON — without this the suite wrote fixture conversations
    into the REAL ~/.config/develcakes/conversations (supervisor measured
    DELTA=4 per run).

    Module-scoped, so monkeypatch (function-scoped) can't be used — manual
    patch/restore, mirroring tests/test_agent_runtime.py:1299-1321. utils/
    config.get_config_dir() consults XDG_CONFIG_HOME lazily on every call,
    so env set here covers construction, migration, and _auto_save alike.

    The tmp root is also stashed in _fixture_config_root so the sentinel
    test (TestIsolationSentinel, round-2 audit #8a) can prove the fixture
    RAN at test time — previously the suite could not detect its own
    isolation regressing (autouse removed → all tests still green). The
    conftest autouse _isolate_config_resolution fixture now overrides
    XDG_CONFIG_HOME per-test, so the live dir may sit under pytest's tmp
    rather than this root; the sentinel accordingly asserts off-real-dir,
    not containment in this root."""
    global _fixture_config_root
    tmp = tempfile.mkdtemp(prefix="spec02-test-config-")
    _fixture_config_root = tmp
    old_xdg = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = tmp
    yield
    _fixture_config_root = None
    if old_xdg is None:
        os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        os.environ["XDG_CONFIG_HOME"] = old_xdg


@pytest.fixture(scope="module", autouse=True)
def _hermetic_audit_flush():
    """_terminate_turn auto-flushes each runtime's AuditLog; the rollback
    tests below exercise real _run_loop → _terminate_turn paths, so without
    this guard a full-suite run would append test data to the REAL
    ~/.config/develcakes/audit-log.jsonl. Same guard as
    tests/test_agent_runtime.py::_hermetic_audit_flush (module-scoped:
    manual patch/restore, since monkeypatch is function-scoped)."""
    from agent.audit import AuditLog

    original = AuditLog.flush_audit_log
    AuditLog.flush_audit_log = unittest.mock.MagicMock(return_value=None)
    yield
    AuditLog.flush_audit_log = original


def _make_runtime(on_error: OnError | None = None) -> AgentRuntime:
    def _ignore_error(
        session_key: str,
        message: str | BaseException,
        *,
        _turn_token: object | None = None,
    ) -> None:
        return None

    def _ignore_delta(
        session_key: str, text: str, *, _turn_token: object | None = None
    ) -> None:
        return None

    rt = AgentRuntime(
        _make_cfg(),
        on_text_delta=_ignore_delta,
        on_error=on_error or _ignore_error,
    )
    rt.start()
    return rt


# ═══════════════════════════════════════════════════════════════════
#  Isolation sentinel (round-2 audit #8a)
# ═══════════════════════════════════════════════════════════════════


class TestIsolationSentinel:
    def test_isolation_active_config_dir_inside_fixture_tmp(self):
        """Round-2 audit #8a: the module's config isolation must be
        self-falsifiable. Mutation evidence: disabling autouse on
        _isolated_config_home left every other test green — only an
        out-of-CI real-dir delta caught it. This sentinel reads
        get_config_dir() LIVE (same lazy resolution the production write
        path uses) and asserts resolution has MOVED off the real dir into
        a sandbox under the system tempdir.

        History note: this originally asserted containment inside the
        module fixture's tmp root. Since conftest gained the autouse
        per-test _isolate_config_resolution fixture (spec-22 audit
        round, 2026-10-11 incident), THAT fixture's monkeypatched
        XDG_CONFIG_HOME wins over this module's raw env set, so the live
        dir lands under pytest's per-test tmp — outside the module root
        but still fully isolated. Asserting module-root containment
        would fail by design; the invariant that matters is off-real-dir
        AND under the system tempdir. If the fixture stops running,
        _fixture_config_root is None — this test FAILS.

        Reads the stash as this module's own global (NOT via
        `import tests.test_error_surfacing` — pytest imports test files
        top-level when tests/ has no __init__.py, so that path can bind a
        SECOND module object whose globals never see the fixture write)."""
        assert _fixture_config_root is not None, (
            "_isolated_config_home fixture did not run — test isolation is "
            "OFF and this suite would write into the REAL config dir"
        )
        live_dir = os.path.realpath(get_config_dir())
        assert live_dir != _REAL_CONFIG_DIR, (
            f"get_config_dir() resolved to {live_dir!r} — the REAL config "
            "dir — inside a test; isolation is not active"
        )
        assert live_dir.startswith(tempfile.gettempdir()), (
            f"get_config_dir() resolved to {live_dir!r}, outside the "
            f"system tempdir {tempfile.gettempdir()!r} — resolution is "
            "not sandboxed"
        )

    def test_isolation_moves_off_real_config_dir(self):
        """Companion sentinel: the fixture must not merely be RUNNING —
        config resolution must have MOVED off the developer's real dir.
        _REAL_CONFIG_DIR is captured at import time (pre-fixture), so a
        live read inside a test can only equal it if the redirect failed
        to take effect (e.g. XDG_CONFIG_HOME set to the real config dir
        by a future refactor, or the autouse fixture removed AND the
        ambient env coincidentally matching). The startswith check above
        would miss that last shape when the fixture tmp root itself sits
        under the real dir."""
        assert _fixture_config_root is not None, (
            "_isolated_config_home fixture did not run — test isolation is "
            "OFF and this suite would write into the REAL config dir"
        )
        live_dir = os.path.realpath(get_config_dir())
        assert live_dir != _REAL_CONFIG_DIR, (
            f"get_config_dir() resolved to {live_dir!r} — the REAL config "
            f"dir — inside a test; XDG_CONFIG_HOME isolation is not "
            "taking effect"
        )


# ═══════════════════════════════════════════════════════════════════
#  Feed card in _do_error
# ═══════════════════════════════════════════════════════════════════


class TestDoErrorFeedCard:
    def test_do_error_publishes_feed_card(self):
        fh = _RecordingFeedHandler()
        h = _make_handler(feed_handler=fh)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")

        h._do_error(sk, "boom")

        assert len(fh.cards) == 1
        card = fh.cards[0]
        assert card.card_type == "system"
        assert card.source == "agent"
        assert card.title == "Turn failed: Coder"
        assert card.body == "boom"
        assert card.metadata["kind"] == "turn_error"
        assert card.metadata["session_key"] == sk

    def test_do_error_card_carries_provider_context(self):
        fh = _RecordingFeedHandler()
        h = _make_handler(feed_handler=fh)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")
        exc = _MakeError(
            "HTTP 401 Unauthorized",
            context={
                "provider": "openrouter",
                "model": "m1",
                "exception_type": "HTTPError",
            },
        )
        h._last_error_exception[sk] = exc

        # A BaseException message takes the friendly_error_message path —
        # for a plain non-network error that is str(exc), unchanged.
        h._do_error(sk, exc)

        assert len(fh.cards) == 1
        card = fh.cards[0]
        assert card.metadata["provider"] == "openrouter"
        assert card.metadata["model"] == "m1"
        assert card.metadata["exception_type"] == "HTTPError"
        # body is the friendly display message, not the repr of the exception
        assert card.body == "HTTP 401 Unauthorized"

    def test_do_error_card_body_capped_at_2000(self):
        """Round-2 audit #8b: the `display_msg[:2000]` slice does real work —
        FeedCardData's own cap is 200_000, so a regression deleting the
        slice previously went undetected (all tests still passed with an
        uncapped 2500-char body). Assert the slice lands: exact cap,
        single card, and metadata intact past the slice."""
        fh = _RecordingFeedHandler()
        h = _make_handler(feed_handler=fh)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")
        long_msg = "X" * 2500

        h._do_error(sk, long_msg)

        assert len(fh.cards) == 1
        card = fh.cards[0]
        assert len(card.body) == 2000
        assert card.body == "X" * 2000  # prefix preserved, tail sliced off
        # Metadata still intact despite the body slice.
        assert card.metadata["session_key"] == sk
        assert card.metadata["kind"] == "turn_error"
        assert card.metadata["provider"] is None
        assert card.metadata["model"] is None
        assert card.metadata["exception_type"] is None

    def test_do_error_non_dict_context_degrades_to_none_card_still_emits(self):
        """Audit #2: a truthy NON-dict _crabcakes_context attachment must not
        escape _do_error as AttributeError. Card still emits; provider/model/
        exception_type degrade to None; lifecycle end_cb still fires."""
        fh = _RecordingFeedHandler()
        end_calls = []
        h = _make_handler(feed_handler=fh)
        h._on_agent_end_cb = end_calls.append
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")
        h._last_error_exception[sk] = _MakeError("corrupt ctx", context="openrouter")
        exc = h._last_error_exception[sk]
        assert exc is not None  # narrow dict value type for _do_error(sk, exc)

        h._do_error(sk, exc)  # must not raise

        assert len(fh.cards) == 1
        card = fh.cards[0]
        assert card.metadata["kind"] == "turn_error"
        assert card.metadata["provider"] is None
        assert card.metadata["model"] is None
        assert card.metadata["exception_type"] is None
        assert end_calls == [sk]

    def test_do_error_raising_add_card_swallowed_end_cb_still_fires(self):
        """Audit #3: add_card raising (lock contention / mid-shutdown) must
        not skip the _on_agent_end_cb lifecycle fire — the activity drawer
        would otherwise stay stuck on "running" forever."""
        fh = _ExplodingFeedHandler()
        end_calls = []
        h = _make_handler(feed_handler=fh)
        h._on_agent_end_cb = end_calls.append
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")

        h._do_error(sk, "boom")  # must not raise

        assert fh.cards == []  # emission failed — swallowed, not recorded
        assert end_calls == [sk]  # lifecycle fired anyway

    def test_do_error_cancel_message_no_card(self):
        """Audit #4: a deliberate user cancel is not a turn-fatal provider
        error — no "Turn failed" card (stop-all would spray one per agent).
        The lifecycle end_cb still fires (drawer must return to idle)."""
        fh = _RecordingFeedHandler()
        end_calls = []
        h = _make_handler(feed_handler=fh)
        h._on_agent_end_cb = end_calls.append
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")

        h._do_error(sk, CANCEL_MESSAGE)

        assert fh.cards == []
        assert end_calls == [sk]

    def test_do_error_no_feed_handler_no_crash(self):
        h = _make_handler(feed_handler=None)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")

        h._do_error(sk, "boom")  # must not raise

        # No card could have been recorded anywhere: _fh is None.

    def test_do_error_stale_token_no_card(self):
        fh = _RecordingFeedHandler()
        h = _make_handler(feed_handler=fh)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")
        current_token = object()
        stale_token = object()
        h._turn_tokens[sk] = current_token

        h._do_error(sk, "stale boom", error_token=stale_token)

        assert fh.cards == []

    def test_do_error_duplicate_completion_no_card(self):
        fh = _RecordingFeedHandler()
        h = _make_handler(feed_handler=fh)
        sk = _uniq()
        h._agents[sk] = _StubAgentDef("Coder")
        h._session_completed.add(sk)

        h._do_error(sk, "duplicate boom")

        assert fh.cards == []


# ═══════════════════════════════════════════════════════════════════
#  Empty-message rollback in _run_loop's exception path
# ═══════════════════════════════════════════════════════════════════


def _seed_conversation(rt, sk, pre_history, project_path: str):
    """Create the conversation; returns it. Pre-history stays BELOW the
    message the turn itself appends — _run_loop appends the user message
    at the end, so pre-history + [user] is the shape at _call_llm time.
    The turn-added empty assistants are appended by the patched _call_llm
    (production adds them mid-turn, after _call_llm returns at :1486)."""
    rt.create_conversation("Coder", sk, project_path)
    conv = rt._conversations[sk]
    conv.messages.extend(pre_history)
    return conv


def _boom_side_effect(rt, turn_messages=()):
    """side_effect for the patched _call_llm reproducing the production
    failure shape: the turn's own assistant messages are appended mid-turn
    (same call sites the loop uses), THEN the turn dies."""

    def _boom(session_key, messages, tools, turn_token=None):
        conv = rt._conversations.get(session_key)
        if conv is not None:
            for m in turn_messages:
                conv.messages.append(m)
        raise RuntimeError("kaboom")

    return _boom


def _user(text="hello"):
    return Message(role=MessageRole.USER, content=text)


def _empty_assistant():
    return Message(role=MessageRole.ASSISTANT, content="", tool_calls=[])


class TestEmptyMessageRollback:
    def test_rollback_removes_trailing_empty_assistant(self, tmp_path):
        errors = []

        def _collect(
            session_key: str,
            message: str | BaseException,
            *,
            _turn_token: object | None = None,
        ) -> None:
            errors.append(message)

        rt = _make_runtime(on_error=_collect)
        sk = _uniq()
        conv = _seed_conversation(rt, sk, [_user("prior answer")], str(tmp_path))

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt, turn_messages=[_empty_assistant()]),
        ):
            rt._run_loop(sk, "hello")  # user added, turn-empty appended, boom

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        # The turn's empty assistant is rolled back; user messages survive.
        assert [m.role for m in conv.messages] == [
            MessageRole.USER,
            MessageRole.USER,
        ]
        assert conv.messages[0].content == "prior answer"
        assert conv.messages[-1].content == "hello"
        assert len(errors) == 1
        rt.stop()

    def test_rollback_keeps_partial_content(self, tmp_path):
        rt = _make_runtime()
        sk = _uniq()
        conv = _seed_conversation(rt, sk, [_user("q")], str(tmp_path))
        partial = Message(role=MessageRole.ASSISTANT, content="partial text")

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt, turn_messages=[partial]),
        ):
            rt._run_loop(sk, "hello")

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        # Partial content is real progress — must NOT be rolled back.
        assert conv.messages[-1] is partial
        assert conv.messages[-1].content == "partial text"
        rt.stop()

    def test_rollback_keeps_tool_call_messages(self, tmp_path):
        from models.conversation import ToolCall

        rt = _make_runtime()
        sk = _uniq()
        conv = _seed_conversation(rt, sk, [_user("q")], str(tmp_path))
        tool_caller = Message(
            role=MessageRole.ASSISTANT,
            content="",
            tool_calls=[ToolCall(call_id="c1", tool_name="read_file", arguments={})],
        )

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt, turn_messages=[tool_caller]),
        ):
            rt._run_loop(sk, "hello")

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        # Empty content but real tool_calls → NOT empty → kept.
        assert conv.messages[-1] is tool_caller
        assert conv.messages[-1].tool_calls[0].call_id == "c1"
        rt.stop()

    def test_rollback_shields_legacy_empty_below_turn_user_message(self, tmp_path):
        """Fix round, audit #5 (comment truth), Debugger probe A: the strip
        is origin-agnostic, but a LEGACY trailing empty sitting BELOW the
        turn's own user message is unreachable — the user message shields
        it. A failed turn must not delete pre-existing history it never
        owned."""
        rt = _make_runtime()
        sk = _uniq()
        # Legacy corrupt trailing empty from some earlier bad write.
        conv = _seed_conversation(rt, sk, [_user("q"), _empty_assistant()], str(tmp_path))

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt),
        ):
            rt._run_loop(sk, "hello")  # turn adds its user msg ABOVE the legacy empty

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        # Trailing message is the turn's user "hello" → strip stops there.
        assert [m.content for m in conv.messages] == ["q", "", "hello"]
        assert conv.messages[1].role is MessageRole.ASSISTANT
        assert conv.messages[1].content == ""  # legacy empty survives — shielded
        rt.stop()

    def test_rollback_deletes_unshielded_legacy_empty_when_user_message_add_fails(self, tmp_path):
        """A pre-existing trailing empty exposed at the tail IS deleted when
        the turn fails before its user message lands — the strip is
        origin-agnostic. Modeled by add_user_message raising.

        NOTE (round-2 audit #9 rename): the prepare-failed path returns at
        runtime :1310, BEFORE the rollback block — no strip runs there — so
        the former name `..._when_prepare_fails` mislabeled this scenario.
        The mechanism under test is the add_user_message raise landing in
        the mid-loop exception path (where the rollback DOES run)."""
        rt = _make_runtime()
        sk = _uniq()
        conv = _seed_conversation(rt, sk, [_user("q"), _empty_assistant()], str(tmp_path))

        def _user_msg_boom(session_key, text):
            raise RuntimeError("user message write failed")

        with unittest.mock.patch.object(
            conv, "add_user_message", side_effect=_user_msg_boom
        ):
            rt._run_loop(
                sk, "hello"
            )  # user msg add raises → mid-loop except → rollback

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        result = rt.get_last_turn_result(sk)
        assert result is not None  # narrow Optional — proven by FAILED above
        assert result.metadata["reason"] == "exception"
        # No user message was added this turn; the trailing empty was
        # exposed → origin-agnostic strip removed it.
        assert [m.role for m in conv.messages] == [MessageRole.USER]
        assert conv.messages[0].content == "q"
        rt.stop()

    def test_rollback_caps_at_five(self, tmp_path):
        rt = _make_runtime()
        sk = _uniq()
        conv = _seed_conversation(rt, sk, [_user("q")], str(tmp_path))
        empties = [_empty_assistant() for _ in range(6)]

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt, turn_messages=empties),
        ):
            rt._run_loop(sk, "hello")

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        # Exactly 5 of the 6 turn-added empties removed (cap), 1 remains —
        # proves the loop terminates instead of draining unbounded.
        assert len(conv.messages) == 3  # user q + user hello + 1 survivor
        assert conv.messages[0].role is MessageRole.USER
        assert conv.messages[1].role is MessageRole.USER
        assert conv.messages[2].role is MessageRole.ASSISTANT
        assert conv.messages[2].content == ""
        assert conv.messages[2].tool_calls == []
        rt.stop()

    def test_rollback_no_conversation_noop(self):
        errors = []

        def _collect(
            session_key: str,
            message: str | BaseException,
            *,
            _turn_token: object | None = None,
        ) -> None:
            errors.append(message)

        rt = _make_runtime(on_error=_collect)
        sk = _uniq()  # never registered in _conversations

        # Must complete without raising: the early no-conversation path
        # fires (FAILED) and the rollback never touches a missing conv.
        with unittest.mock.patch.object(
            rt, "_call_llm", side_effect=RuntimeError("kaboom")
        ):
            rt._run_loop(sk, "hello")

        assert rt.get_turn_state(sk) is TurnStatus.FAILED
        result = rt.get_last_turn_result(sk)
        assert result is not None
        assert result.metadata["reason"] == "no_conversation"
        assert len(errors) == 1
        rt.stop()


# ═══════════════════════════════════════════════════════════════════
#  Mid-loop cancel dispatches use the CANCEL_MESSAGE constant (round-2 audit #6)
# ═══════════════════════════════════════════════════════════════════


class TestMidLoopCancelDispatchConstants:
    """SPEC-02 fix round 2, audit #6: the MID-LOOP cancel site in
    _run_loop (the ``session_key in _cancelled`` user check) previously
    dispatched the short form ``error="Cancelled"``, which bypasses the
    handler's CANCEL_MESSAGE skip and emits a spurious "Turn failed" card
    on every deliberate mid-loop cancel (supervisor probe: "Cancelled" →
    1 card, "Cancelled by user" → 0 cards). The site must emit the
    constant — these tests FAIL against the bare literals (falsifier) and
    pin the exact metadata so the site stays distinguishable.

    SPEC-61 A1: the shared global-flag shutdown check (and its
    "shutdown" reason) is gone; CANCELLED's only reason is "user".

    Deterministic by construction: the check runs at the top of the tool
    loop BEFORE the first _call_llm, so pre-seeding the signal and calling
    _run_loop directly needs no threads and no real cancel() dispatch."""

    @staticmethod
    def _collector(errors):
        def _collect(
            session_key: str,
            message: str | BaseException,
            *,
            _turn_token: object | None = None,
        ) -> None:
            errors.append(message)

        return _collect

    def test_cancelled_set_site_dispatches_cancel_message(self, tmp_path):
        errors = []
        rt = _make_runtime(on_error=self._collector(errors))
        sk = _uniq()
        _seed_conversation(rt, sk, [_user("q")], str(tmp_path))

        call_llm = unittest.mock.MagicMock(return_value={})
        rt._cancelled.add(sk)  # pre-seed: per-session cancel check fires
        with unittest.mock.patch.object(rt, "_call_llm", call_llm):
            rt._run_loop(sk, "hello")

        assert rt.get_turn_state(sk) is TurnStatus.CANCELLED
        result = rt.get_last_turn_result(sk)
        assert result is not None
        assert result.metadata["reason"] == "user"
        assert errors == [CANCEL_MESSAGE]
        call_llm.assert_not_called()
        rt.stop()


# ═══════════════════════════════════════════════════════════════════
#  End-to-end persistence: failed turns save no empty assistant messages
# ═══════════════════════════════════════════════════════════════════


class TestFailedTurnPersistence:
    def test_failed_turn_persists_no_empty_assistant(self, tmp_path):
        """The original failure mode, end to end: a turn that dies mid-loop
        must not leave trailing empty assistant messages in the persisted
        conversation JSON (the placeholder-masking poison on reload).

        Composition note (fix round): the module-level _isolated_config_home
        fixture redirects XDG_CONFIG_HOME, and _auto_save resolves the write
        dir via utils.config.get_config_dir() lazily at save time — so this
        test asserts against get_config_dir() itself (whatever env wins)
        rather than assuming HOME or XDG precedence."""
        rt = _make_runtime()
        sk = _uniq()
        _seed_conversation(rt, sk, [_user("q")], str(tmp_path))

        with unittest.mock.patch.object(
            rt,
            "_call_llm",
            side_effect=_boom_side_effect(rt, turn_messages=[_empty_assistant()]),
        ):
            rt._run_loop(sk, "hello")  # FAILED → _terminate_turn → _auto_save

        from agent.persistence import conversation_store_name

        path = os.path.join(
            _config_dir(), "conversations",
            conversation_store_name(sk, str(tmp_path)),
        )
        assert os.path.exists(path), f"expected persisted conversation at {path}"
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        # user "q" (pre-history) + user "hello" (added by _run_loop) — no
        # empty assistant entry survived the rollback before _auto_save ran.
        assert [m["role"] for m in data["messages"]] == ["user", "user"]
        assert data["messages"][-1]["content"] == "hello"
        rt.stop()


# ── SPEC-69 Wave 2 — prose-violation feed card (ARH, §2.4) ────────────────
#
# The completion callback carries only (session_key, text); TurnResult
# metadata never reaches it. The card path reads the terminal result back
# via get_last_turn_result(). These tests exercise that seam with a fake
# runtime holding one terminal result, driving the PUBLIC
# _on_response_complete entry (no GLib → inline _do_response_complete,
# whose _crh is None here, so it returns right after the ended/completed
# bookkeeping) — the same headless idiom as TestDoErrorFeedCard above.


class _FakeTurnResult:
    """Duck-typed TurnResult stand-in for the prose-card seam."""

    def __init__(self, metadata, status="completed"):
        self.metadata = metadata
        self.status = status  # plain str — the duck-typed guard accepts it
        self.text = ""


class _FakeRuntimeWithResult:
    """Minimal runtime: get_conversation + get_last_turn_result."""

    def __init__(self, session_key, result):
        self._session_key = session_key
        self._result = result

    def get_conversation(self, session_key):
        return object() if session_key == self._session_key else None

    def get_last_turn_result(self, session_key):
        return self._result if session_key == self._session_key else None


def _make_prose_handler(feed, metadata, session_key="agent:coder"):
    """ARH with a recording feed handler and one fake runtime whose
    terminal result carries ``metadata`` (None → result is None)."""
    h = _make_handler(feed)
    result = None if metadata is None else _FakeTurnResult(metadata)
    h._runtimes["Coder"] = _FakeRuntimeWithResult(session_key, result)
    return h


class TestProseLintFeedCard:
    """SPEC-69 §2.4: exactly one non-actionable card iff violations present."""

    def test_present_posts_exactly_one_non_actionable_card(self):
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["over_limit", "sentence_length"],
            "prose_char_count": 1200,
        })
        h._on_response_complete("agent:coder", "long answer")

        assert len(feed.cards) == 1
        card = feed.cards[0]
        assert isinstance(card, FeedCardData)
        assert card.card_type == "agent_action"
        assert card.title == "Prose lint: 2 violation(s)"
        assert card.file_path is None
        assert not (card.metadata or {}).get("needs_approval")
        assert FeedCardData.is_actionable(card.card_type, card.metadata) is False
        assert FeedCardData.is_informational(card.card_type, card.metadata) is True
        assert "over_limit" in card.body
        assert "sentence_length" in card.body
        assert "1200" in card.body

    def test_absent_and_empty_post_zero_cards(self):
        for metadata in ({}, {"prose_violations": []}):
            feed = _RecordingFeedHandler()
            h = _make_prose_handler(feed, metadata)
            h._on_response_complete("agent:coder", "clean answer")
            assert feed.cards == []

    def test_hard_rules_sort_first_in_body(self):
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["sentence_length", "non_english", "over_limit"],
            "prose_char_count": 42,
        })
        h._on_response_complete("agent:coder", "mixed answer")

        assert len(feed.cards) == 1
        body_lines = [line for line in feed.cards[0].body.splitlines()
                      if line.startswith("- ")]
        assert body_lines[0] == "- non_english"
        assert body_lines[1] == "- over_limit"
        assert body_lines[2] == "- sentence_length"

    def test_none_metadata_and_missing_result_post_zero_no_exception(self):
        # metadata=None on the result …
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, None)
        # _make_prose_handler(None) → result None; swap in a metadata=None one.
        h._runtimes["Coder"] = _FakeRuntimeWithResult(
            "agent:coder", _FakeTurnResult(None))
        h._on_response_complete("agent:coder", "anything")
        assert feed.cards == []

        # … and no terminal result at all.
        feed2 = _RecordingFeedHandler()
        h2 = _make_prose_handler(feed2, None)
        h2._on_response_complete("agent:coder", "anything")
        assert feed2.cards == []

    def test_details_in_body_and_character_cap(self):
        feed = _RecordingFeedHandler()
        violations = [f"rule_{i}" for i in range(30)] + ["over_limit"]
        details = ["detail line " + "x" * 500 for _ in range(30)]
        h = _make_prose_handler(feed, {
            "prose_violations": violations,
            "prose_char_count": 12345,
            "prose_details": details,
        })
        h._on_response_complete("agent:coder", "verbose answer")

        assert len(feed.cards) == 1
        card = feed.cards[0]
        assert card.title == "Prose lint: 31 violation(s)"
        assert len(card.body) <= 2000
        assert card.body.startswith("- over_limit")
        assert "… and 19 more" in card.body

    def test_duplicate_completion_posts_once(self):
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["over_limit"],
            "prose_char_count": 1001,
        })
        h._on_response_complete("agent:coder", "first")
        h._on_response_complete("agent:coder", "first")
        assert len(feed.cards) == 1

    def test_current_turn_token_posts_card(self):
        """Audit MEDIUM #4: the current-token completion is carded."""
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["over_limit"],
            "prose_char_count": 1200,
        })
        token = object()
        h._turn_tokens["agent:coder"] = token
        h._on_response_complete("agent:coder", "long answer", token)
        assert len(feed.cards) == 1

    def test_stale_turn_token_posts_zero_cards(self):
        """Audit MEDIUM #4: a stale-token completion drops the card,
        mirroring the _do_response_complete guard."""
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["over_limit"],
            "prose_char_count": 1200,
        })
        current, stale = object(), object()
        h._turn_tokens["agent:coder"] = current
        h._on_response_complete("agent:coder", "late old answer", stale)
        assert feed.cards == []
        # The guard must not burn the dedup stamp: the real
        # (current-token) completion still posts exactly one card.
        h._on_response_complete("agent:coder", "long answer", current)
        assert len(feed.cards) == 1

    def test_failed_post_redelivery_still_posts_one_card(self):
        """Audit MEDIUM #5: when add_card raises, no dedup stamp is
        written, so redelivering the same completion posts exactly
        one card once the feed recovers. Completion never breaks."""
        metadata = {
            "prose_violations": ["over_limit"],
            "prose_char_count": 1200,
        }
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, metadata)
        exploding = _ExplodingFeedHandler()
        h.set_feed_handler(exploding)
        h._on_response_complete("agent:coder", "long answer")  # must not raise
        assert exploding.cards == []
        h.set_feed_handler(feed)
        h._on_response_complete("agent:coder", "long answer")  # redelivery
        assert len(feed.cards) == 1
        h._on_response_complete("agent:coder", "long answer")  # duplicate
        assert len(feed.cards) == 1

    def test_new_result_object_after_eviction_still_posts(self):
        """Audit MEDIUM #5: dedup keys on the held result object, so a
        replacement result (the old one evicted) is never suppressed."""
        feed = _RecordingFeedHandler()
        h = _make_prose_handler(feed, {
            "prose_violations": ["over_limit"],
            "prose_char_count": 1200,
        })
        h._on_response_complete("agent:coder", "first answer")
        assert len(feed.cards) == 1
        # Next turn: a NEW result object replaces the old in the runtime.
        second = _FakeTurnResult({
            "prose_violations": ["over_limit"],
            "prose_char_count": 1300,
        })
        h._runtimes["Coder"] = _FakeRuntimeWithResult("agent:coder", second)
        h._on_response_complete("agent:coder", "second answer")
        assert len(feed.cards) == 2

    def test_no_feed_handler_and_no_runtime_post_zero(self):
        # No feed handler wired → nothing (and no exception).
        h = _make_prose_handler(None, {"prose_violations": ["over_limit"]})
        h._on_response_complete("agent:coder", "quiet")

        # Feed handler wired but no runtime holds the session → nothing.
        feed = _RecordingFeedHandler()
        h2 = _make_handler(feed)
        h2._on_response_complete("agent:coder", "quiet")
        assert feed.cards == []
