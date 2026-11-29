"""SPEC-68 §2.1/§2.2 (feature 1) — the persisted UI-state file.

Plain suite: no GTK (the window wiring is exercised by the Wave 2 headless
smoke). The autouse `_isolate_config_resolution` fixture in conftest points
HOME and XDG_CONFIG_HOME at a per-test tmp dir, so every ui_state_path()
here is throwaway.

Covers R-68-1 and R-68-2.
"""

import json
import os
import stat

import pytest

from utils import ui_state
from utils.config import get_config_dir
from utils.ui_state import load_ui_state, save_ui_state, ui_state_path

ALL_KEYS = {
    "width": 1024,
    "height": 768,
    "h_pane": 300,
    "v_pane": 500,
    "chat_pane": 400,
    "left_page": 2,
    "last_project_name": "proj",
    "last_project_path": "/tmp/proj",
    "solo_targets": {"agent:pm": "agent:pm"},
}


def _write_raw(payload) -> str:
    """Write payload (already a Python object/str) to ui_state_path()."""
    path = ui_state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        if isinstance(payload, str):
            fh.write(payload)
        else:
            json.dump(payload, fh)
    return path


# ── path + round trip (R-68-2) ──────────────────────────────────────────


class TestPathAndRoundTrip:
    def test_path_is_in_config_dir(self):
        assert ui_state_path() == os.path.join(get_config_dir(), "ui-state.json")

    def test_path_does_not_create_the_directory(self, tmp_path, monkeypatch):
        target = tmp_path / "never"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(target))
        monkeypatch.delenv("HOME", raising=False)
        ui_state_path()
        assert not (target / "develcakes").exists()

    def test_round_trip_all_seven_keys(self):
        save_ui_state(ALL_KEYS)
        assert load_ui_state() == ALL_KEYS

    def test_saved_file_mode_is_0600(self):
        save_ui_state({"width": 900})
        mode = stat.S_IMODE(os.stat(ui_state_path()).st_mode)
        assert mode == 0o600

    def test_save_leaves_no_temp_file_behind(self):
        save_ui_state(ALL_KEYS)
        directory = os.path.dirname(ui_state_path())
        strays = [n for n in os.listdir(directory) if n.endswith(".tmp")]
        assert strays == []
        assert os.listdir(directory) == ["ui-state.json"]

    def test_second_save_replaces_first(self):
        save_ui_state({"width": 900, "left_page": 1})
        save_ui_state({"width": 1200})
        assert load_ui_state() == {"width": 1200}

    def test_save_rejects_non_dict(self):
        with pytest.raises(TypeError):
            save_ui_state(["not", "a", "dict"])  # type: ignore[arg-type]

    def test_save_propagates_oserror(self, tmp_path, monkeypatch):
        """SPEC-68 §2.1: OSError reaches the caller so the window can log it."""
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))

        def _boom(src, dst):
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", _boom)
        with pytest.raises(OSError):
            save_ui_state({"width": 900})


# ── load: never raises (R-68-1) ─────────────────────────────────────────


class TestLoadNeverRaises:
    def test_missing_file_returns_empty_dict(self):
        assert load_ui_state() == {}

    def test_top_level_list_returns_empty_dict(self):
        _write_raw([1, 2, 3])
        assert load_ui_state() == {}

    def test_top_level_string_returns_empty_dict(self):
        _write_raw('"just a string"')
        assert load_ui_state() == {}

    def test_top_level_scalar_returns_empty_dict(self):
        _write_raw("42")
        assert load_ui_state() == {}

    def test_corrupt_json_returns_empty_dict(self):
        _write_raw("{not json at all")
        assert load_ui_state() == {}

    def test_empty_file_returns_empty_dict(self):
        _write_raw("")
        assert load_ui_state() == {}

    def test_directory_in_place_of_file_returns_empty_dict(self):
        path = ui_state_path()
        os.makedirs(path, exist_ok=True)
        assert load_ui_state() == {}

    def test_absolute_oserror_returns_empty_dict(self, monkeypatch):
        _write_raw(ALL_KEYS)

        def _boom(*args, **kwargs):
            raise OSError("permission denied")

        monkeypatch.setattr("builtins.open", _boom)
        assert load_ui_state() == {}


# ── clamping (R-68-1) ───────────────────────────────────────────────────


class TestClamping:
    @pytest.mark.parametrize(
        "key,value,expected",
        [
            ("width", 639, 640),      # below floor → clamps UP
            ("width", 100, 640),      # far below → clamps UP
            ("width", 9999, 3840),    # above ceiling → clamps DOWN
            ("width", 1920, 1920),    # in range → untouched
            ("height", 479, 480),
            ("height", 5000, 2160),
            ("h_pane", 79, 80),
            ("h_pane", 5000, 4000),
            ("v_pane", 0, 80),
            ("chat_pane", 401, 401),
            ("left_page", -1, 0),
            ("left_page", 9, 3),
        ],
    )
    def test_boundaries_clamp_not_drop(self, key, value, expected):
        _write_raw({key: value})
        assert load_ui_state() == {key: expected}

    def test_boundary_values_are_kept_exactly(self):
        _write_raw({"width": 640, "height": 2160, "left_page": 3})
        assert load_ui_state() == {"width": 640, "height": 2160, "left_page": 3}


# ── wrong types are dropped (R-68-1) ────────────────────────────────────


class TestWrongTypesDropped:
    @pytest.mark.parametrize("key", list(ui_state._NUMERIC_KEYS))
    def test_bool_is_not_an_int(self, key):
        _write_raw({key: True})
        assert load_ui_state() == {}

    @pytest.mark.parametrize("key", list(ui_state._NUMERIC_KEYS))
    def test_false_is_not_an_int_either(self, key):
        _write_raw({key: False})
        assert load_ui_state() == {}

    @pytest.mark.parametrize(
        "value", ["1024", 10.5, None, [1], {"a": 1}]
    )
    def test_non_int_numbers_dropped(self, value):
        _write_raw({"width": value})
        assert load_ui_state() == {}

    @pytest.mark.parametrize("key", ["last_project_name", "last_project_path"])
    def test_non_str_project_values_dropped(self, key):
        _write_raw({key: 42})
        assert load_ui_state() == {}

    def test_unknown_keys_are_not_returned(self):
        _write_raw({"width": 900, "unknown_key": "x"})
        assert load_ui_state() == {"width": 900}

    def test_partial_state_keeps_only_valid_keys(self):
        _write_raw({"width": 900, "height": "tall", "left_page": True})
        assert load_ui_state() == {"width": 900}


# ── solo_targets validation ─────────────────────────────────────────────


class TestSoloTargets:
    def test_valid_map_round_trips(self):
        _write_raw({"solo_targets": {"agent:pm": "agent:pm"}})
        assert load_ui_state() == {"solo_targets": {"agent:pm": "agent:pm"}}

    def test_none_values_dropped(self):
        """ProjectHandler._solo_targets values are str | None; None = no target."""
        _write_raw({"solo_targets": {"agent:pm": "agent:pm", "agent:dev": None}})
        assert load_ui_state() == {"solo_targets": {"agent:pm": "agent:pm"}}

    def test_non_str_value_dropped(self):
        _write_raw({"solo_targets": {"agent:pm": 7, "agent:dev": "agent:dev"}})
        assert load_ui_state() == {"solo_targets": {"agent:dev": "agent:dev"}}

    def test_non_str_key_dropped_by_the_cleaner(self):
        # JSON object keys are always strings on the wire, so the non-str KEY
        # rule is only reachable through the cleaner's public helper (e.g. a
        # caller passing a Python dict straight to it).
        assert ui_state._clean_solo_targets({"agent:pm": "agent:pm", 7: "agent:x"}) == {
            "agent:pm": "agent:pm"
        }

    @pytest.mark.parametrize("value", ["str", 5, ["a"], None])
    def test_non_dict_solo_targets_becomes_empty(self, value):
        _write_raw({"solo_targets": value})
        assert load_ui_state() == {"solo_targets": {}}

    def test_all_values_invalid_leaves_empty_dict(self):
        _write_raw({"solo_targets": {"a": None, "b": None}})
        assert load_ui_state() == {"solo_targets": {}}


# ── the clamp helper directly ───────────────────────────────────────────


class TestClampHelper:
    def test_clamps_inside_range(self):
        assert ui_state._clamp_int(5, 0, 10) == 5

    def test_clamps_low_and_high(self):
        assert ui_state._clamp_int(-5, 0, 10) == 0
        assert ui_state._clamp_int(50, 0, 10) == 10

    def test_rejects_bool_and_non_int(self):
        assert ui_state._clamp_int(True, 0, 10) is None
        assert ui_state._clamp_int("5", 0, 10) is None
        assert ui_state._clamp_int(None, 0, 10) is None
