# utils/ui_state.py — SPEC-68 §2.1: the ONE persisted-UI-state file.
#
# Stdlib only, no GTK (architecture rule: utils/ stays GTK-free). The window
# gathers the values and applies them; this module owns the file format, the
# clamp policy, and the atomic write. Restored state is ADVISORY (SPEC-68
# principle 1): the loader never raises, and anything it cannot validate is
# dropped so startup always reaches the window.

from __future__ import annotations

import json
import logging
import os
import tempfile

from utils.config import get_config_dir

logger = logging.getLogger(__name__)

_STATE_FILENAME = "ui-state.json"

# Clamp ranges, SPEC-68 §2.1. 0 is NOT a "no value" sentinel here — the
# window decides whether a read is meaningful (it skips get_width() == 0
# before saving); the loader clamps whatever int it is given.
_WIDTH_RANGE = (640, 3840)
_HEIGHT_RANGE = (480, 2160)
_PANE_RANGE = (80, 4000)
_LEFT_PAGE_RANGE = (0, 3)

_NUMERIC_KEYS = {
    "width": _WIDTH_RANGE,
    "height": _HEIGHT_RANGE,
    "h_pane": _PANE_RANGE,
    "v_pane": _PANE_RANGE,
    "chat_pane": _PANE_RANGE,
    "left_page": _LEFT_PAGE_RANGE,
}
_STRING_KEYS = ("last_project_name", "last_project_path")
_SOLO_KEY = "solo_targets"


def ui_state_path() -> str:
    """<config_dir>/ui-state.json. Does not create the directory."""
    return os.path.join(get_config_dir(), _STATE_FILENAME)


def _clamp_int(value: object, lo: int, hi: int) -> int | None:
    """Clamp an int to [lo, hi]; None for anything that is not a real int.

    `bool` is a subclass of `int` in Python, so `True` would otherwise pass
    the isinstance check and persist as 1. SPEC-68 §7 says a bool is dropped,
    so it is rejected explicitly BEFORE the int check.
    """
    if isinstance(value, bool):
        return None
    if not isinstance(value, int):
        return None
    return max(lo, min(hi, value))


def _clean_solo_targets(value: object) -> dict[str, str]:
    """Keep only str→str pairs; anything else is dropped.

    The window passes `dict(ProjectHandler._solo_targets)`, whose values are
    `str | None` (None = no solo target for that project), so None values are
    dropped here rather than persisted.
    """
    if not isinstance(value, dict):
        return {}
    return {
        k: v for k, v in value.items()
        if isinstance(k, str) and isinstance(v, str)
    }


def load_ui_state() -> dict:
    """Return a dict of persisted UI state, validated and clamped.

    Missing file, OSError, JSONDecodeError, or a non-dict top level returns
    {}. Numbers are clamped at read time; wrong types are dropped (bool is
    not an int). Never raises.
    """
    path = ui_state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        logger.debug("ui-state unreadable (%s): %s", path, e)
        return {}
    except Exception as e:  # noqa: BLE001 — advisory state must never break startup
        logger.debug("ui-state load failed (%s): %s", path, e)
        return {}

    if not isinstance(raw, dict):
        return {}

    state: dict = {}
    for key, (lo, hi) in _NUMERIC_KEYS.items():
        if key in raw:
            clamped = _clamp_int(raw[key], lo, hi)
            if clamped is not None:
                state[key] = clamped
    for key in _STRING_KEYS:
        if isinstance(raw.get(key), str):
            state[key] = raw[key]
    if _SOLO_KEY in raw:
        state[_SOLO_KEY] = _clean_solo_targets(raw[_SOLO_KEY])
    return state


def save_ui_state(state: dict) -> None:
    """Atomically replace ui_state_path() with `state`, mode 0o600.

    Written to a temp file in the SAME directory then `os.replace`d, so a
    crash mid-write cannot leave a truncated file where the loader would read
    it. OSError propagates: the caller (the window's close/solo handlers)
    logs it and still returns False from _on_close_request.
    """
    if not isinstance(state, dict):
        raise TypeError(f"save_ui_state expects dict, got {type(state).__name__}")

    path = ui_state_path()
    directory = os.path.dirname(path) or "."
    # The config dir is not created by get_config_dir(); the save path is the
    # one place allowed to create it (SPEC-68 §2.1 says ui_state_path does
    # not create it — that is about the accessor, not about saving).
    os.makedirs(directory, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=".ui-state-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        # Never leave the temp file behind for the next run's "no *.tmp"
        # assertion or for a confused operator.
        try:
            os.unlink(tmp_path)
        except OSError:
            logger.debug("ui-state temp cleanup failed: %s", tmp_path)
        raise
