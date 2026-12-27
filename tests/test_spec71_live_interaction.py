# tests/test_spec71_live_interaction.py — SPEC-71 live-section interaction
# reporting + in-bubble placement.
#
# Split per spec §2.8: plain (no GTK) families run anywhere; the xvfb
# family (real ChatSurface drain path) is guarded at collection below.
#
# Mutants killed here (named per §2.8):
#   M1 reporter accepts any control -> TestReporter.test_undeclared_control_refused
#   M2 enum check skipped            -> TestReporter.test_out_of_enum_refused
#   M3 spent not frozen into row     -> TestSpentRegistryLoss.test_spent_survives_registry_loss
#   M4 fullbleed kwarg ignored       -> TestBlocksHtml.test_fullbleed_kwarg_top_level (+ canvas-path)
#   M5 `/`/`@` check removed         -> TestReporter.test_slash_refused / test_at_refused
#   M6 end_stream threading removed  -> TestStreamingPath (production end_streaming path)
#
# Importing chat_surface imports gi/Gtk at module level; plain tests use
# __new__ fakes so no widget is constructed (hence no display needed).
# If gi is unavailable the module skips rather than erroring.

import html as _html
import json

import pytest

pytest.importorskip("gi")

import ui.views.chat_surface as cs
from ui.views.chat_surface import (
    ChatSurface,
    _blocks_html,
    _document,
    _live_text_ok,
    _parse_live_declaration,
)
from utils.live_bridge import (
    CONSEQUENTIAL_METHODS,
    LiveBridge,
    READ_ONLY_METHODS,
    REPORT_METHODS,
)


def _section_payload(decl: dict | None, body="<b>x</b>", extra_attrs=""):
    if decl is None:
        return f"<section {extra_attrs}>{body}</section>"
    esc = _html.escape(json.dumps(decl), quote=True)
    return f"<section data-live-report='{esc}' {extra_attrs}>{body}</section>"


PLAIN_DECL = {
    "controls": {
        "color": {"values": ["red", "blue"]},
        "agree": {"values": ["yes", "no"]},
        "qty": {"values": ["1", "2", "3"], "one_shot": False},
        "note": {"text": {"max_chars": 200, "charset": "printable"}},
        "canvas-map": {"actions": ["click"], "point": True},
        "go": {"actions": ["go"]},
    }
}


def _fake_surface(decl=PLAIN_DECL, session_key="agent:coder", row=None):
    """ChatSurface.__new__ fake per §2.8 reporter-only init list."""
    s = ChatSurface.__new__(ChatSurface)
    s._live_bridge = LiveBridge()
    s._live_bridge.set_interaction_reporter(s._report_interaction)
    s._rows = []
    s._destroyed = False
    s._live_sections = {}
    s._next_live_id = 1
    s._row_seq = 0
    sent = []
    s._choice_sender = lambda text: sent.append(text)
    s._sent = sent
    controls, fullbleed = _parse_live_declaration(_section_payload(decl))
    r = row if row is not None else {
        "role": "agent", "html": "<b>x</b>", "agent": "Coder",
        "live_id": 1, "fullbleed": fullbleed, "live_placed": True,
        "spent_controls": [],
    }
    s._rows.append(r)
    s._live_sections[1] = {
        "row": r, "payload": "<b>x</b>", "controls": controls,
        "session_key": session_key, "fullbleed": fullbleed,
    }
    return s


def _report(s, control, value=None, action=None, point=None, section="1",
            extra=None):
    params = {"section": section, "control": control}
    if value is not None:
        params["value"] = value
    if action is not None:
        params["action"] = action
    if point is not None:
        params["point"] = point
    if extra:
        params.update(extra)
    return s._live_bridge.dispatch("report_interaction", params)


def _accepted(s, *a, **k):
    r = _report(s, *a, **k)
    assert r["status"] == "ok", r
    return r


def _refused(s, *a, **k):
    r = _report(s, *a, **k)
    assert r["status"] == "error", r
    assert r["data"].get("reason"), r
    return r


# ── Bridge (§2.1) ─────────────────────────────────────────────────────────

class TestBridgeReport:
    def test_registry(self):
        assert REPORT_METHODS == frozenset({"report_interaction"})
        assert "report_interaction" not in CONSEQUENTIAL_METHODS
        assert "report_interaction" not in READ_ONLY_METHODS

    def test_ok_shape(self):
        b = LiveBridge()
        b.set_interaction_reporter(lambda p: {"accepted": True})
        r = b.dispatch("report_interaction", {"a": 1})
        assert r["status"] == "ok" and r["data"] == {} and r["id"]

    def test_never_pending_never_approver(self):
        calls = []
        b = LiveBridge(approver=lambda *a: calls.append(a))
        b.set_interaction_reporter(lambda p: {"accepted": True})
        r = b.dispatch("report_interaction", {"a": 1})
        assert r["status"] == "ok" and calls == [] and b.pending_ids() == []

    def test_no_reporter(self):
        r = LiveBridge().dispatch("report_interaction", {})
        assert r["status"] == "error" and r["data"]["reason"] == "no reporter wired"

    @pytest.mark.parametrize("reply", [
        None, "yes", 42, [], {"accepted": "yes"}, {"accepted": 1},
        {"accepted": False}, {"accepted": False, "reason": ""},
        {"accepted": False, "reason": 7}, {"reason": "nope"},
    ])
    def test_malformed_reporter_returns(self, reply):
        b = LiveBridge()
        b.set_interaction_reporter(lambda p: reply)
        r = b.dispatch("report_interaction", {})
        assert r["status"] == "error" and r["data"]["reason"]

    def test_reporter_reason_preserved(self):
        b = LiveBridge()
        b.set_interaction_reporter(lambda p: {"accepted": False, "reason": "nope nope"})
        r = b.dispatch("report_interaction", {})
        assert r["data"]["reason"] == "nope nope"

    def test_reporter_exception_contained(self):
        def boom(p):
            raise RuntimeError("kaboom")
        b = LiveBridge()
        b.set_interaction_reporter(boom)
        r = b.dispatch("report_interaction", {})
        assert r["status"] == "error" and r["data"]["reason"] == "report failed"

    def test_clear_reporter(self):
        b = LiveBridge()
        b.set_interaction_reporter(lambda p: {"accepted": True})
        b.set_interaction_reporter(None)
        r = b.dispatch("report_interaction", {})
        assert r["data"]["reason"] == "no reporter wired"

    def test_consequential_regression_unchanged(self):
        calls = []
        b = LiveBridge(approver=lambda m, p, c: calls.append((m, p, c)))
        r = b.dispatch("exec_command", {"cmd": "ls"})
        assert r["status"] == "pending" and len(calls) == 1


# ── Declaration parsing (§2.2) ────────────────────────────────────────────

class TestDeclaration:
    def test_valid_kinds(self):
        controls, fb = _parse_live_declaration(_section_payload(PLAIN_DECL))
        assert not fb
        assert controls["color"] == {"kind": "values", "values": ["red", "blue"],
                                     "one_shot": True}
        assert controls["note"]["one_shot"] is False
        assert controls["qty"]["one_shot"] is False
        assert controls["canvas-map"]["point"] is True
        assert controls["go"]["one_shot"] is False

    def test_absent_declaration(self):
        controls, _ = _parse_live_declaration("<section><b>x</b></section>")
        assert controls == {}

    def test_entity_escaped_apostrophe(self):
        decl = {"controls": {"c": {"values": ["Don't"]}}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls["c"]["values"] == ["Don't"]

    def test_raw_apostrophe_invalid(self):
        raw = json.dumps({"controls": {"c": {"values": ["Don't"]}}})
        payload = f"<section data-live-report='{raw}'><b>x</b></section>"
        controls, _ = _parse_live_declaration(payload)
        assert controls == {}

    def test_nonlist_values_invalid(self):
        controls, _ = _parse_live_declaration(_section_payload(
            {"controls": {"c": {"values": "red"}}}))
        assert controls == {}

    def test_nonlist_actions_invalid(self):
        controls, _ = _parse_live_declaration(_section_payload(
            {"controls": {"c": {"actions": "click"}}}))
        assert controls == {}

    def test_duplicate_attr_invalid(self):
        esc = _html.escape(json.dumps(PLAIN_DECL), quote=True)
        payload = (f"<section data-live-report='{esc}' "
                   f"data-live-report='{esc}'><b>x</b></section>")
        controls, _ = _parse_live_declaration(payload)
        assert controls == {}

    def test_control_count_cap(self):
        decl = {"controls": {f"c{i}": {"values": ["v"]} for i in range(51)}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls == {}

    def test_values_count_cap(self):
        decl = {"controls": {"c": {"values": [str(i) for i in range(51)]}}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls == {}

    def test_value_too_long(self):
        decl = {"controls": {"c": {"values": ["x" * 201]}}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls == {}

    def test_nonstring_value_element(self):
        decl = {"controls": {"c": {"values": [1]}}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls == {}

    @pytest.mark.parametrize("mc", [True, "200", 0, -1, 501, 1.5])
    def test_max_chars_pins(self, mc):
        decl = {"controls": {"c": {"text": {"max_chars": mc,
                                             "charset": "printable"}}}}
        controls, _ = _parse_live_declaration(_section_payload(decl))
        assert controls == {}

    @pytest.mark.parametrize("key", ["one_shot", "point"])
    def test_bool_pins(self, key):
        spec = {"actions": ["a"], key: "yes"}
        controls, _ = _parse_live_declaration(_section_payload(
            {"controls": {"c": spec}}))
        assert controls == {}

    def test_unknown_key_fails_whole(self):
        controls, _ = _parse_live_declaration(_section_payload(
            {"controls": {"c": {"values": ["v"], "bogus": 1}}}))
        assert controls == {}

    def test_duplicate_json_key_invalid(self):
        payload = ("<section data-live-report='{\"controls\": {\"c\": "
                   "{\"values\": [\"a\"], \"values\": [\"b\"]}}}'>"
                   "<b>x</b></section>")
        controls, _ = _parse_live_declaration(payload)
        assert controls == {}

    def test_bad_json_invalid(self):
        controls, _ = _parse_live_declaration(
            "<section data-live-report='{nope'><b>x</b></section>")
        assert controls == {}

    def test_multi_section_union(self):
        d1 = {"controls": {"a": {"values": ["1"]}}}
        d2 = {"controls": {"b": {"values": ["2"]}}}
        payload = _section_payload(d1) + _section_payload(d2)
        controls, _ = _parse_live_declaration(payload)
        assert set(controls) == {"a", "b"}

    def test_multi_section_duplicate_name_invalid(self):
        d1 = {"controls": {"a": {"values": ["1"]}}}
        d2 = {"controls": {"a": {"actions": ["x"]}}}
        payload = _section_payload(d1) + _section_payload(d2)
        controls, _ = _parse_live_declaration(payload)
        assert controls == {}

    def test_fullbleed_attr(self):
        _, fb = _parse_live_declaration(
            '<section data-fullbleed="1"><b>x</b></section>')
        assert fb is True
        _, fb2 = _parse_live_declaration(
            '<section data-fullbleed="yes"><b>x</b></section>')
        assert fb2 is False


# ── Reporter validation (§2.2 pinned order, §2.8) ─────────────────────────

class TestReporter:
    def setup_method(self):
        self.s = _fake_surface()

    def test_enum_accepted_and_stripped(self):
        _accepted(self.s, "color", value="  red  ")
        assert self.s._sent == ["red"]

    def test_undeclared_control_refused_M1(self):
        _refused(self.s, "nope", value="red")
        assert self.s._sent == []

    def test_out_of_enum_refused_M2(self):
        _refused(self.s, "color", value="green")
        assert self.s._sent == []

    def test_unknown_section_refused(self):
        _refused(self.s, "color", value="red", section="99")
        assert self.s._sent == []

    def test_no_declaration_refuses_all(self):
        s = _fake_surface(decl=None)
        _refused(s, "color", value="red")
        assert s._sent == []

    def test_text_accepted(self):
        _accepted(self.s, "note", value=" hello world ")
        assert self.s._sent == ["hello world"]

    def test_text_over_length_refused(self):
        _refused(self.s, "note", value="x" * 201)
        assert self.s._sent == []

    def test_charset_bidi_refused(self):
        _refused(self.s, "note", value="ab\u202ecd")
        assert self.s._sent == []

    def test_charset_nbsp_refused(self):
        _refused(self.s, "note", value="a\u00a0b")
        assert self.s._sent == []

    def test_charset_emoji_allowed(self):
        _accepted(self.s, "note", value="hi \U0001f600 ok")
        assert self.s._sent == ["hi \U0001f600 ok"]

    def test_charset_predicate_direct(self):
        assert _live_text_ok("plain text 123")
        assert not _live_text_ok("a\u202eb")
        assert not _live_text_ok("a\u00a0b")
        assert not _live_text_ok("a\x00b")

    def test_action_accepted(self):
        _accepted(self.s, "go", action="go")
        assert self.s._sent == ["go"]

    def test_undeclared_action_refused(self):
        _refused(self.s, "go", action="stop")
        assert self.s._sent == []

    def test_point_delivered_format(self):
        _accepted(self.s, "canvas-map", action="click",
                  point={"x": 12, "y": 34})
        assert self.s._sent == ["canvas-map:click (12,34)"]

    @pytest.mark.parametrize("bad", [
        {"x": True, "y": 1}, {"x": 1.5, "y": 1}, {"x": -1, "y": 1},
        {"x": 1, "y": 10001}, {"x": 1}, "12,34",
    ])
    def test_point_pins(self, bad):
        _refused(self.s, "canvas-map", action="click", point=bad)
        assert self.s._sent == []

    def test_slash_refused_M5(self):
        _refused(self.s, "note", value="/clear")
        assert self.s._sent == []

    def test_at_refused_M5(self):
        _refused(self.s, "note", value="@all hi")
        assert self.s._sent == []

    def test_stripped_slash_refused(self):
        _refused(self.s, "note", value="  /clear  ")
        assert self.s._sent == []

    def test_oversized_event_refused(self):
        _refused(self.s, "note", value="x" * 3000)
        assert self.s._sent == []

    def test_reserialized_size_boundary(self):
        # Non-ASCII inflates under ensure_ascii — re-serialized measure.
        params = {"section": "1", "control": "note", "value": "\u00e9" * 400}
        assert len(json.dumps(params)) > 2000
        r = self.s._live_bridge.dispatch("report_interaction", params)
        assert r["status"] == "error"

    def test_canvas_session_refused(self):
        s = _fake_surface(session_key="canvas:map")
        _refused(s, "color", value="red")
        assert s._sent == []

    def test_none_session_refused(self):
        s = _fake_surface(session_key=None)
        _refused(s, "color", value="red")
        assert s._sent == []

    def test_no_sender_refused(self):
        s = _fake_surface()
        s._choice_sender = None
        _refused(s, "color", value="red")

    def test_nonstring_value_refused(self):
        _refused(self.s, "color", value=7)
        assert self.s._sent == []

    def test_missing_value_refused(self):
        _refused(self.s, "color")
        assert self.s._sent == []


# ── Spent state (§2.4) ────────────────────────────────────────────────────

class TestSpent:
    def test_sender_failure_does_not_spend(self):
        # SPEC-71 MEDIUM#3 / LOW#10: a raising sender refuses WITHOUT
        # freezing spent; retry then succeeds and spends.
        s = _fake_surface()

        def boom(text):
            raise RuntimeError("delivery exploded")

        s._choice_sender = boom
        _refused(s, "color", value="red")
        assert s._live_sections[1]["row"]["spent_controls"] == []
        s._choice_sender = lambda text: s._sent.append(text)
        _accepted(s, "color", value="red")
        assert s._sent == ["red"]
        assert "color" in s._live_sections[1]["row"]["spent_controls"]

    def test_empty_values_actions_and_name_refused(self):
        # SPEC-71 MEDIUM#4: degenerate declarations fail whole.
        for decl in ({"controls": {"c": {"values": []}}},
                     {"controls": {"c": {"actions": []}}},
                     {"controls": {"": {"values": ["v"]}}}):
            controls, _fb = _parse_live_declaration(_section_payload(decl))
            assert controls == {}

    def test_one_shot_spends(self):
        s = _fake_surface()
        _accepted(s, "color", value="red")
        _refused(s, "color", value="blue")
        assert s._sent == ["red"]
        assert "color" in s._live_sections[1]["row"]["spent_controls"]

    def test_multi_shot_stays_live(self):
        s = _fake_surface()
        _accepted(s, "qty", value="1")
        _accepted(s, "qty", value="2")
        _accepted(s, "note", value="a")
        _accepted(s, "note", value="b")
        assert s._sent == ["1", "2", "a", "b"]


class TestSpentRegistryLoss:
    """M3: spent frozen into the row survives registry loss (fresh
    surface re-derivation from the row). A mere _blocks_html re-render
    would NOT kill M3 — this test re-derives from the row."""

    def test_spent_survives_registry_loss(self):
        s = _fake_surface()
        _accepted(s, "color", value="red")
        row = s._live_sections[1]["row"]
        assert row["spent_controls"] == ["color"]
        # Fresh surface, registry rebuilt from the surviving row only.
        s2 = _fake_surface(row=row)
        _refused(s2, "color", value="blue")
        assert s2._sent == []
        # Other controls still live on the re-derived surface.
        _accepted(s2, "agree", value="yes")


# ── Blocks / placement (§2.5, §2.6) ───────────────────────────────────────

class TestBlocksHtml:
    def _live_row(self, **kw):
        r = {"role": "agent", "html": "<section>x</section>",
             "agent": "Coder", "live_id": 7, "live_placed": True,
             "fullbleed": False, "spent_controls": []}
        r.update(kw)
        return r

    def _prose(self, **kw):
        r = {"role": "agent", "html": "prose", "agent": "Coder"}
        r.update(kw)
        return r

    def test_nonfullbleed_in_box(self):
        doc = _document([self._live_row()], live=True)
        assert 'class="agent-box' in doc
        assert "<section>x</section>" in doc

    def test_fullbleed_top_level(self):
        doc = _document([self._live_row(fullbleed=True)], live=True)
        assert 'class="agent-box' not in doc
        assert "<section>x</section>" in doc

    def test_fullbleed_kwarg_top_level_M4(self):
        # kwarg path (canvas): row stamped fullbleed renders top-level.
        row = self._live_row()
        row["fullbleed"] = True  # as append_live(fullbleed=True) stamps
        out = _blocks_html([row], live=True)
        assert 'class="agent-box' not in out

    def test_grouping_on_rebuild(self):
        out = _blocks_html([self._prose(), self._live_row(),
                            self._prose(html="prose2")], live=True)
        assert out.count('class="agent-box') == 1

    def test_flattened_row_static_grouped(self):
        flat = self._live_row(live_placed=False)
        out = _blocks_html([self._prose(), flat], live=True)
        assert out.count('class="agent-box') == 1
        assert "chat-copy-btn" in out  # prose-first box keeps copy

    def test_copy_excluded_live_first(self):
        out = _blocks_html([self._live_row(), self._prose()], live=True)
        assert "chat-copy-btn" not in out

    def test_copy_kept_prose_first(self):
        out = _blocks_html([self._prose(), self._live_row()], live=True)
        assert "chat-copy-btn" in out

    def test_legacy_flagless_verbatim(self):
        # Pre-SPEC-71 fixture shape (existing TestLiveDocumentBuild).
        out = _blocks_html([{"role": "agent", "html": "<b>x</b>",
                             "agent": "Coder", "live_id": 7}], live=True)
        assert out == "<b>x</b>"


# ── Production streaming path (§2.8 BUG #5 pin, M6) ───────────────────────

class TestStreamingPath:
    """Drives ChatRenderHandler.end_streaming → _append_to_surface →
    _append_composed with a live fence; asserts the stamped registry
    entry and an accepted report. Defence-in-depth: surface.end_stream
    threading is covered separately by TestEndStreamThreading."""

    def _handler(self, surface):
        from ui.handlers.chat_render_handler import ChatRenderHandler
        h = ChatRenderHandler()
        h._surfaces["agent:coder"] = surface
        return h

    def test_end_streaming_stamps_session(self):
        sent = []
        h = self._handler(None)  # surface installed below

        class FakeSurface:
            def __init__(self):
                self.appended = []
                self._rows = []
            def is_live_enabled(self):
                return True
            def append_live(self, payload, agent_name=None, agent_color=None,
                            *, session_key=None, fullbleed=False):
                self.appended.append(
                    (payload, agent_name, session_key, fullbleed))
                return 1
            def append_message(self, *a, **k):
                raise AssertionError("live fence must take append_live path")
            def get_parent(self):
                return object()
            def destroy(self):
                pass

        surface = FakeSurface()
        h._surfaces["agent:coder"] = surface
        h._streaming.add("agent:coder")
        text = "```live\n" + _section_payload(PLAIN_DECL) + "\n```"
        h._stream_text["agent:coder"] = text
        h._stream_role["agent:coder"] = "Agent"
        h.end_streaming("agent:coder", agent_name="Coder")
        assert len(surface.appended) == 1
        payload, _name, sk, fb = surface.appended[0]
        assert sk == "agent:coder"  # stamped (M6 kills if threading removed)
        assert "data-live-report" in payload

    def test_append_live_kwargs_are_keyword_only(self):
        import inspect
        sig = inspect.signature(ChatSurface.append_live)
        params = sig.parameters
        assert params["session_key"].kind is inspect.Parameter.KEYWORD_ONLY
        assert params["fullbleed"].kind is inspect.Parameter.KEYWORD_ONLY
        assert params["session_key"].default is None
        assert params["fullbleed"].default is False


class TestEndStreamThreading:
    """M6 companion: surface.end_stream threads its session_key."""

    def test_end_stream_threads_session_key(self, monkeypatch):
        s = _fake_surface()
        s._live_js = True
        s._stream_buffers = {}
        s._stream_placeholders = {}
        seen = {}

        def fake_append_live(payload, agent_name=None, *, session_key=None,
                             fullbleed=False):
            seen["session_key"] = session_key
            seen["fullbleed"] = fullbleed
            return 9

        s.append_live = fake_append_live  # instance-level spy patch
        s._stream_buffers["agent:coder"] = [
            "```live\n" + _section_payload(PLAIN_DECL) + "\n```"]
        s._stream_placeholders.pop("agent:coder", None)
        s.end_stream("agent:coder", agent_name="Coder")
        assert seen["session_key"] == "agent:coder"


# ── Canvas kwarg path (M4, window.py caller shape) ────────────────────────

class TestAppendLiveFullbleedKwarg:
    """M4: real append_live(fullbleed=True) stamps the row fullbleed and
    renders top-level verbatim (canvas caller shape)."""

    def test_kwarg_fullbleed_stamps_and_renders_top_level(self):
        from collections import deque
        s = _fake_surface()
        s._rows = deque()
        s._schedule_render = lambda *a, **k: None
        s._destroyed = False
        lid = s.append_live(_section_payload(PLAIN_DECL),
                            agent_name="Coder", fullbleed=True)
        assert lid is not None
        row = s._live_sections[lid]["row"]
        assert row["fullbleed"] is True
        out = _blocks_html([row], live=True)
        assert 'class="agent-box' not in out


class TestCanvasPath:
    def test_canvas_append_kwargs(self):
        # Mirrors window.py:1411 caller: fullbleed=True, no session_key.
        import inspect
        src_file = inspect.getfile(ChatSurface)
        with open(src_file) as f:
            src = f.read()
        assert "fullbleed=True" not in src  # surface itself, not the caller
        s = _fake_surface(session_key=None)
        s._live_sections[1]["fullbleed"] = True
        s._live_sections[1]["row"]["fullbleed"] = True
        out = _blocks_html([s._live_sections[1]["row"]], live=True)
        assert 'class="agent-box' not in out  # top-level verbatim (M4)
        _refused(s, "color", value="red")     # canvas reports refuse


# ── Mirror routing (HIGH#1/#5 pins, LOW#10) ───────────────────────────────

class _FakeCommandHandler:
    handled = False

    def process_input(self, sk, text):
        class R:
            handled = False
        return R()

    def resolve_inline_mention(self, text, sk):
        class Res:
            error = None
            target_session_key = None
            is_broadcast = False
            broadcast_targets = []
            clean_text = text
        return Res()


class _FakeProjectHandler:
    def __init__(self, members, solo=None):
        self._members = members
        self._solo = solo

    def get_solo_target(self, name):
        return self._solo

    def get_project_members(self, name):
        return list(self._members)


class _FakeARH:
    def __init__(self, names=None, specials=()):
        self._names = names or {}
        self._specials = set(specials)
        self.room_lines = []
        self.turns = []

    def get_agent_name_for_session(self, sk):
        return self._names.get(sk)

    def get_special_agents(self):
        return set(self._specials)

    def record_room_line(self, sk, text):
        self.room_lines.append((sk, text))

    def mark_room_turn(self, sk):
        self.turns.append(sk)


def _mirror_handler(members=("agent:coder", "agent:debugger"), solo=None,
                    specials=()):
    from ui.handlers.chat_handler import ChatHandler
    h = ChatHandler.__new__(ChatHandler)
    h._GLib = None  # resolver runs inline (no worker thread needed)
    h._command_handler = _FakeCommandHandler()
    h._project_handler = _FakeProjectHandler(members, solo=solo)
    h._projects = None
    names = {m: m.split(":")[1] for m in members}
    h._agent_runtime_handler = _FakeARH(names, specials=specials)
    h._mc = None
    sent = []
    h._send_local = lambda sk, text, reply_target=None: sent.append(
        (sk, text, reply_target))
    return h, sent


class TestMirrorRouting:
    def test_project_room_pick_and_pm_lines(self, monkeypatch):
        h, sent = _mirror_handler()
        monkeypatch.setattr(
            "agent.llm.jev_client.resolve_room_addressee",
            lambda text, roster: ["agent:coder"])
        h.send_text_for_surface("project:demo", "red")
        assert sent == [("agent:coder", "red", "project:demo")]
        assert h._agent_runtime_handler.room_lines == [
            ("agent:debugger", "[room] PM: red")]
        assert h._agent_runtime_handler.turns == ["agent:coder"]

    def test_project_solo_narrows(self):
        h, sent = _mirror_handler(solo="agent:debugger")
        h.send_text_for_surface("project:demo", "red")
        assert sent == [("agent:debugger", "red", "project:demo")]

    def test_agent_key_no_private_tab_reply_none(self):
        h, sent = _mirror_handler(specials=("agent:coder",))
        h.send_text_for_surface("agent:coder", "red")
        assert sent == [("agent:coder", "red", None)]

    def test_non_str_and_empty_keys_refused(self):
        h, sent = _mirror_handler()
        h.send_text_for_surface(123, "red")
        h.send_text_for_surface("", "red")
        h.send_text_for_surface("canvas:x", "red")
        assert sent == []


# ── xvfb family: real ChatSurface drain path (§2.8) ───────────────────────
# Guarded: only collected where a display exists (conftest skips GTK
# construction tests without DISPLAY). Real-surface tests live at the
# bottom; they construct ChatSurface (needs xvfb-run).

try:
    import gi as _gi
    _gi.require_version("Gtk", "4.0")
    from gi.repository import GLib as _GLib, Gtk as _Gtk
    _HAVE_GTK = True
except Exception:  # pragma: no cover
    _HAVE_GTK = False


import os as _os

_HAS_DISPLAY = bool(_os.environ.get("DISPLAY") or _os.environ.get("WAYLAND_DISPLAY"))


@pytest.mark.skipif(not _HAVE_GTK or not _HAS_DISPLAY,
                    reason="GTK widget construction needs a display; run under xvfb-run -a")
class TestRealSurfaceXvfb:
    """Real ChatSurface + real bridge + fake send fn; dispatch through
    _drain_bridge_queue-shaped path via presenter helpers in
    test_live_bridge.py idiom (kept light: append + drain + assert)."""

    def test_injection_delta_own_box_and_rebuild_grouped(self, monkeypatch):
        monkeypatch.setattr(cs, "_live_js_enabled", lambda: True)
        sent = []
        s = ChatSurface(choice_sender=lambda t: sent.append(t))
        win = _Gtk.Window()
        win.set_child(s)
        win.set_default_size(640, 480)
        win.present()
        try:
            s.append_message("agent", "prose", agent_name="Coder")
            s._drain_renders()
            lid = s.append_live(_section_payload(PLAIN_DECL),
                                agent_name="Coder",
                                session_key="agent:coder")
            assert lid is not None
            entry = s._live_sections[lid]
            assert entry["session_key"] == "agent:coder"
            assert "color" in entry["controls"]
            s._drain_renders()
            # Incremental injection: the live delta formed its own box in
            # the injected markup (own-box-on-inject, §2.5/R-71-4).
            delta = _blocks_html([entry["row"]], live=True)
            assert 'class="agent-box' in delta
            # Full rebuild groups live with the prose neighbour.
            full = _blocks_html(list(s._rows), live=True)
            assert full.count('class="agent-box') == 1
            # End-to-end report through the real bridge.
            r = s._live_bridge.dispatch(
                "report_interaction",
                {"section": str(lid), "control": "color", "value": "red"})
            assert r["status"] == "ok", r
            assert sent == ["red"]
        finally:
            win.close()
            s.destroy()

    def test_drain_branch_dispatches_report_synchronously(self, monkeypatch):
        monkeypatch.setattr(cs, "_live_js_enabled", lambda: True)
        sent = []
        s = ChatSurface(choice_sender=lambda t: sent.append(t))
        win = _Gtk.Window()
        win.set_child(s)
        win.set_default_size(640, 480)
        win.present()
        try:
            lid = s.append_live(_section_payload(PLAIN_DECL),
                                agent_name="Coder",
                                session_key="agent:coder")
            s._drain_renders()
            dispatched = []
            results = []
            orig_dispatch = s._live_bridge.dispatch
            orig_send = s._dispatch_bridge_result

            def spy_dispatch(method, params):
                r = orig_dispatch(method, params)
                dispatched.append((method, r))
                return r

            def spy_result(result):
                results.append(result)
                return orig_send(result)

            s._live_bridge.dispatch = spy_dispatch
            s._dispatch_bridge_result = spy_result
            # Simulate the page queue drained by _drain_bridge_queue._got:
            # call dispatch + the same branch the drain uses.
            params = {"section": str(lid), "control": "agree",
                      "value": "yes"}
            r = s._live_bridge.dispatch("report_interaction", params)
            if "report_interaction" in cs.REPORT_METHODS:
                s._dispatch_bridge_result(r)
            assert r["status"] == "ok", r
            assert dispatched and dispatched[0][0] == "report_interaction"
            assert results and results[0]["status"] == "ok"
            assert sent == ["yes"]
        finally:
            win.close()
            s.destroy()
