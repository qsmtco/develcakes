# tests/test_spec69_runtime_gate.py
# SPEC-69 acceptance R-69-6..8 for the runtime seam in agent/runtime.py.
# House pattern: real AgentRuntime, _call_llm patched at the boundary,
# _run_loop driven synchronously (as tests/test_agent_runtime.py).
# No GTK imports.

import unittest.mock
import uuid

import pytest

from agent.runtime import AgentRuntime
import agent.prose_lint as pl


@pytest.fixture(scope="module", autouse=True)
def _hermetic_audit_flush():
    """Same guard as tests/test_agent_runtime.py: _terminate_turn now
    auto-flushes the AuditLog; keep test entries out of the real log."""
    from agent.audit import AuditLog
    original = AuditLog.flush_audit_log
    AuditLog.flush_audit_log = unittest.mock.MagicMock(return_value=None)
    yield
    AuditLog.flush_audit_log = original


def _uniq(prefix="spec69"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _make_cfg(**overrides):
    from agent.config import AgentConfig, LLMProviderConfig
    kwargs = dict(
        providers={
            "openai": LLMProviderConfig(
                name="openai",
                base_url="https://api.openai.com/v1",
                api_key="test-key",
                default_model="gpt-4o",
                caller="openai",
            )
        },
        default_provider="openai",
        default_model="openai/gpt-4o",
        max_tool_iterations=5,
        tool_timeout_seconds=30,
        auto_save_conversations=False,
    )
    kwargs.update(overrides)
    return AgentConfig(**kwargs)


def _resp(content="Done.", tool_calls=None):
    msg = {"content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {
        "choices": [{"message": msg}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
    }


def _tool_call(call_id, name="list_files"):
    return {
        "id": call_id,
        "function": {"name": name, "arguments": '{"path": "."}'},
    }


LONG_OK = "The file is ready. Open it and check the change carefully today."
OVER = "word " * 250  # 1250 chars -> over_limit hard


class TestProseGateRetry:
    def test_hard_violation_retries_once_and_delivers_corrected_only(self, tmp_path):
        """R-69-6: first reply over limit -> one correction injected,
        turn does not terminate; second reply is the delivered text and
        the superseded reply is absent from the persisted transcript."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        calls = []

        def mock(sk2, msgs, tools, **kwargs):
            calls.append(msgs)
            if len(calls) == 1:
                return _resp(OVER)
            return _resp(LONG_OK)

        with unittest.mock.patch.object(rt, "_call_llm", mock):
            rt._run_loop(sk, "say something")

        assert len(calls) == 2, f"expected exactly one retry, got {len(calls)} calls"
        assert complete == [LONG_OK], f"delivered: {complete!r}"
        conv = rt.get_conversation(sk)
        assistant_texts = [
            m.content for m in conv.messages if m.role.value == "assistant"
        ]
        assert LONG_OK in assistant_texts
        assert OVER not in assistant_texts, "superseded reply persisted"
        assert _resp(OVER)["choices"][0]["message"]["content"] not in assistant_texts
        # The correction reached the model through the pending channel on
        # the retried call (transient user message, so _call_llm mock sees
        # it in msgs only if _call_llm_once ran — it did not, _call_llm is
        # mocked directly). The pending channel is popped inside
        # _call_llm_once, below this mock, so assert the queue state:
        # retry was consumed on the second pass is not observable here;
        # instead assert the retry counter spent exactly one.
        assert rt._prose_retries.get(sk, 0) == 1
        result = rt._turn_results.get((sk, rt._turn_tokens.get(sk)))
        if result is not None:
            assert result.text == LONG_OK
        rt.stop()

    def test_counter_resets_next_turn(self, tmp_path):
        """R-69-6 (reset): a new turn starts with a fresh budget."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))

        def mock(sk2, msgs, tools, **kwargs):
            return _resp(OVER)

        with unittest.mock.patch.object(rt, "_call_llm", mock):
            rt._run_loop(sk, "turn one")
        assert rt._prose_retries.get(sk, 0) == 1

        # Second turn: over-limit again -> retry happens again (budget
        # reset by _run_loop entry), flag records violations, no loops.
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)
        with unittest.mock.patch.object(rt, "_call_llm", mock):
            rt._run_loop(sk, "turn two")
        assert rt._prose_retries.get(sk, 0) == 1
        assert complete == [OVER]  # flagged, delivered, never truncated
        assert len(complete[0]) == len(OVER)
        rt.stop()

    def test_flag_after_budget_spent_records_meta(self, tmp_path):
        """R-69-6/7 ladder end: retry spent, still over -> flag with
        prose_violations in metadata, text delivered in full."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))

        def mock(sk2, msgs, tools, **kwargs):
            return _resp(OVER)

        with unittest.mock.patch.object(rt, "_call_llm", mock):
            rt._run_loop(sk, "go")

        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None, "turn never terminated"
        assert result.text == OVER
        assert "over_limit" in result.metadata.get("prose_violations", [])
        assert result.metadata.get("prose_char_count") == len(OVER)
        rt.stop()

    def test_clean_reply_no_retry_no_violations(self, tmp_path):
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        calls = []
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        def mock(sk2, msgs, tools, **kwargs):
            calls.append(1)
            return _resp(LONG_OK)

        with unittest.mock.patch.object(rt, "_call_llm", mock):
            rt._run_loop(sk, "hi")
        assert calls == [1]
        assert complete == [LONG_OK]
        assert rt._prose_retries.get(sk, 0) == 0
        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None
        assert "prose_violations" not in result.metadata
        rt.stop()

    def test_soft_only_delivers_and_records(self, tmp_path):
        """Ruling 3: soft violations never block; they are recorded."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)
        passed_text = "The file was changed by the agent today."
        with unittest.mock.patch.object(
            rt, "_call_llm", lambda sk2, m, t, **k: _resp(passed_text)
        ):
            rt._run_loop(sk, "did you change it")
        assert complete == [passed_text]
        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None
        assert "passive_voice" in result.metadata.get("prose_violations", [])
        rt.stop()


class TestCorrectionInjectionOnWire:
    def test_correction_injected_into_second_wire_messages(self, tmp_path):
        """Audit MEDIUM #3: drive the REAL _call_llm -> _call_llm_once
        (failover disabled) with the provider stubbed at the registry
        boundary, and assert the correction string is present in the
        SECOND wire messages. A mutant that breaks the
        _pending_stuck_messages pop inside _call_llm_once fails here
        while every _call_llm-mocked test stays green.
        _on_text_delta stays None so the blocking branch runs."""
        rt = AgentRuntime(_make_cfg(provider_failover_enabled=False))
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        assert rt._on_text_delta is None, "test must take the blocking branch"
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        wire_calls = []

        class _StubProvider:
            def call(self, **kwargs):
                wire_calls.append(list(kwargs["messages"]))
                if len(wire_calls) == 1:
                    return _resp(OVER)
                return _resp(LONG_OK)

        with unittest.mock.patch(
            "agent.runtime._get_provider", lambda caller: _StubProvider()
        ):
            rt._run_loop(sk, "say something")

        assert len(wire_calls) == 2, f"expected one retry, got {len(wire_calls)}"
        first_wire = [str(m.get("content", "")) for m in wire_calls[0]]
        second_wire = [str(m.get("content", "")) for m in wire_calls[1]]
        assert not any("prose note" in c for c in first_wire), first_wire
        assert any("prose note" in c for c in second_wire), second_wire
        assert any("over_limit" in c for c in second_wire), second_wire
        # Injection rides the stuck-detection prefix after the system msg.
        roles = [m.get("role") for m in wire_calls[1]]
        assert roles[0] == "system", wire_calls[1]
        assert "Stuck-detection intervention" in second_wire[1], second_wire
        assert complete == [LONG_OK], complete
        assert rt._prose_retries.get(sk, 0) == 1
        rt.stop()

    def test_retry_fires_at_iteration_boundary_judge_disarmed(self, tmp_path):
        """SPEC-69 fix-round Item 2: primary text-only path at the
        loop guard. With the SPEC-60 judge disarmed (hard cap <= soft
        line) and max_tool_iterations=1, the over-limit first reply
        lands at iteration == max_iter. The prose retry must still
        fire (a prose retry is not a tool iteration): two wire calls,
        the second carrying the correction, delivered text corrected.
        Pre-fix the guard `iteration < max_iter` exits right after the
        retry `continue`, so the correction is never sent and the
        turn dies FAILED — indistinguishable from a spent-budget flag
        on the card alone."""
        rt = AgentRuntime(_make_cfg(
            provider_failover_enabled=False,
            max_tool_iterations=1,
            tool_iteration_hard_cap=1,
        ))
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        assert rt._on_text_delta is None, "test must take the blocking branch"
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        wire_calls = []

        class _StubProvider:
            def call(self, **kwargs):
                wire_calls.append(list(kwargs["messages"]))
                if len(wire_calls) == 1:
                    return _resp(OVER)
                return _resp(LONG_OK)

        with unittest.mock.patch(
            "agent.runtime._get_provider", lambda caller: _StubProvider()
        ):
            rt._run_loop(sk, "say something")

        assert len(wire_calls) == 2, (
            f"prose retry dead at the iteration boundary: "
            f"{len(wire_calls)} wire call(s), complete={complete!r}"
        )
        second_wire = [str(m.get("content", "")) for m in wire_calls[1]]
        assert any("prose note" in c for c in second_wire), second_wire
        assert complete == [LONG_OK], complete
        assert rt._prose_retries.get(sk, 0) == 1
        rt.stop()


class TestEmptyFollowupRetry:
    def test_long_tool_segment_retries_and_pairing_intact(self, tmp_path):
        """Empty-followup seam: over-limit accumulated segment retries
        once. Clearing turn_text_segments excludes superseded text from
        the delivered text; removing the placeholder excludes it from
        the persisted final message; the tool-call messages stay, so
        normalize_tool_history pairing with their tool results is
        intact."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        calls = []
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        def mock(sk2, msgs, tools, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _resp(OVER, tool_calls=[_tool_call("c1")])
            if len(calls) == 2:
                return _resp("")
            return _resp(LONG_OK)

        from agent.tools import ToolResult
        with unittest.mock.patch.object(rt, "_call_llm", mock), \
                unittest.mock.patch(
                    "agent.tools.execute_tool",
                    return_value=ToolResult(success=True, output="ok"),
                ):
            rt._run_loop(sk, "do the thing")

        assert len(calls) == 3, f"expected one prose retry, calls={len(calls)}"
        assert complete == [LONG_OK], f"delivered: {complete!r}"
        assert OVER not in complete[0]
        assert rt._prose_retries.get(sk, 0) == 1
        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None
        assert result.text == LONG_OK
        # Tool pairing intact: the tool result survives in the transcript.
        conv = rt.get_conversation(sk)
        tool_msgs = [m for m in conv.messages if m.role.value == "tool"]
        assert tool_msgs, "tool result was suppressed"
        # Superseded placeholder excluded from persisted final message set.
        assistant_texts = [
            m.content for m in conv.messages if m.role.value == "assistant"
        ]
        assert "[completed after tool execution]" not in assistant_texts
        rt.stop()

    def test_empty_followup_budget_spent_flags(self, tmp_path):
        """Second over-limit on this path: budget spent, flag, deliver."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        calls = []
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        def mock(sk2, msgs, tools, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _resp(OVER, tool_calls=[_tool_call("c1")])
            if len(calls) == 2:
                return _resp("")
            if len(calls) == 3:
                return _resp(OVER, tool_calls=[_tool_call("c2")])
            return _resp("")

        from agent.tools import ToolResult
        with unittest.mock.patch.object(rt, "_call_llm", mock), \
                unittest.mock.patch(
                    "agent.tools.execute_tool",
                    return_value=ToolResult(success=True, output="ok"),
                ):
            rt._run_loop(sk, "do the thing")

        assert complete == [OVER]
        assert rt._prose_retries.get(sk, 0) == 1
        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None
        assert "over_limit" in result.metadata.get("prose_violations", [])
        rt.stop()


class TestHardCapClose:
    def test_graceful_close_flags_without_retry(self, tmp_path):
        """R-69-7: _graceful_iteration_close delivers with a flag,
        never retries, never truncates."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)
        conv = rt.get_conversation(sk)

        rt._graceful_iteration_close(
            sk, conv, rt._turn_tokens.get(sk), 100, 0, 0, True,
            prior_text=OVER,
        )

        assert complete and OVER in complete[0]
        assert "[tool loop closed" in complete[0]
        assert rt._prose_retries.get(sk, 0) == 0
        assert rt._pending_stuck_messages.get(sk) in (None, [])
        token = rt._turn_tokens.get(sk)
        result = rt._turn_results.get((sk, token))
        assert result is not None
        assert "over_limit" in result.metadata.get("prose_violations", [])
        rt.stop()


class TestGateNeverRaises:
    def test_checker_exception_delivers_original(self, tmp_path):
        """R-69-8: a checker exception logs and delivers the original."""
        rt = AgentRuntime(_make_cfg())
        rt.start()
        sk = _uniq()
        rt.create_conversation("Coder", sk, str(tmp_path))
        complete = []
        rt._on_response_complete = lambda sk2, t: complete.append(t)

        def boom(*a, **k):
            raise RuntimeError("checker exploded")

        with unittest.mock.patch.object(rt, "_call_llm", lambda sk2, m, t, **k: _resp(LONG_OK)), \
                unittest.mock.patch.object(pl, "check_prose", boom):
            # runtime imported check_prose by value; patch both names.
            with unittest.mock.patch("agent.runtime.check_prose", boom):
                rt._run_loop(sk, "hi")

        assert complete == [LONG_OK]
        assert rt._prose_retries.get(sk, 0) == 0
        rt.stop()

    def test_gate_unit_never_raises_bad_config(self, tmp_path):
        rt = AgentRuntime(_make_cfg())
        meta = {}
        with unittest.mock.patch(
            "agent.runtime.load_prose_config",
            side_effect=RuntimeError("config gone"),
        ):
            text, retry = rt._prose_gate(_uniq(), LONG_OK, meta)
        assert (text, retry) == (LONG_OK, False)
        assert meta == {}
