"""SPEC-68 §2.4 — the model's view of ```image fences.

The chat surface renders a ```image fence as an inline data: URI
(render/html.py). This module is the SEPARATE wire-side step that turns the
SAME fences into provider image parts at the `_call_llm_once` boundary, so a
model sees the picture and not a local path.

Stdlib only, no GTK, no network, no state — pure functions. The read policy
(extensions, 8 MiB cap, allowed roots, fail-closed) is NOT reimplemented
here: it comes from utils.image_paths.read_image_data_uri, the single
implementation the display path also uses.

Two caller families, per SPEC-68:
  * OpenAI-shaped (openai / openrouter / zai) and anthropic -> content
    becomes a list of text + {"type":"image_url",...} parts. Anthropic gets
    the SAME OpenAI shape here; agent/llm/convert.py maps it to Anthropic
    blocks. This module never emits Anthropic blocks.
  * anything else, including minimax and "" -> fences become
    "[image omitted]" and content stays a string, because the provider
    cannot carry image parts.
"""

from __future__ import annotations

import logging
import re

from utils.image_paths import read_image_data_uri

logger = logging.getLogger(__name__)

# The fence tag, its body (the path), and the closing fence. \r?\n tolerates
# CRLF; IGNORECASE tolerates ```IMAGE, which is what the display path does.
_IMAGE_FENCE = re.compile(r"```image[ \t]*\r?\n(.+?)\r?\n```", re.DOTALL | re.IGNORECASE)

# Callers whose wire format accepts an OpenAI-shaped content list.
_IMAGE_PART_CALLERS = frozenset({"openai", "openrouter", "zai", "anthropic"})

# SPEC-68 §7: four images per message; further fences degrade to the note.
_MAX_IMAGES_PER_MESSAGE = 4

_OMITTED = "[image omitted]"


def _copy_message(msg: dict) -> dict:
    """Shallow copy of one message; a list content is copied part-deep too.

    The returned structure never aliases the caller's list, so "never mutates
    input" holds even if a provider adapter rewrites a part in place.
    """
    new_msg = dict(msg)
    content = msg.get("content")
    if isinstance(content, list):
        new_msg["content"] = [
            dict(part) if isinstance(part, dict) else part for part in content
        ]
    return new_msg


def _string_content(content: str) -> str:
    """Non-image callers: replace every fence with the omission note."""
    return _IMAGE_FENCE.sub(_OMITTED, content)


def _part_content(content: str) -> list[dict]:
    """Image-capable callers: split on the fence, emit text/image parts."""
    parts: list[dict] = []
    text_buf: list[str] = []
    images = 0

    def _flush_text() -> None:
        if not text_buf:
            return
        text = "".join(text_buf)
        text_buf.clear()
        if text:
            parts.append({"type": "text", "text": text})

    # re.split with one capture group yields [text, path, text, path, …, text].
    for index, segment in enumerate(_IMAGE_FENCE.split(content)):
        if index % 2 == 0:
            text_buf.append(segment)  # ordinary text between fences
            continue
        uri = read_image_data_uri(segment.strip()) if images < _MAX_IMAGES_PER_MESSAGE else None
        if uri is None:
            # Unreadable path, or past the 4-image cap, or a 5th fence.
            text_buf.append(_OMITTED)
            continue
        _flush_text()
        parts.append({"type": "image_url", "image_url": {"url": uri}})
        images += 1

    _flush_text()
    return parts


def apply_image_parts(messages: list[dict], caller: str) -> list[dict]:
    """Return a new message list with ```image fences turned into image parts.

    `messages` is not mutated. For each USER message whose content is a str,
    the fence is split out; a fence whose read_image_data_uri returns None
    becomes "[image omitted]".

    caller in {"openai", "openrouter", "zai", "anthropic"} -> content is a
    list of {"type":"text","text":…} / {"type":"image_url","image_url":{"url":…}}
    parts, at most 4 images per message (further fences -> "[image omitted]").
    "anthropic" gets the same OpenAI shape: convert_messages_for_anthropic
    maps it later; this function never emits Anthropic blocks.

    Any other caller (minimax, "", an unknown name) -> fences become
    "[image omitted]" and content stays a string.

    A user message with no fence, non-user roles, and already-list content are
    copied unchanged.
    """
    if not isinstance(messages, list):
        raise ValueError(
            f"apply_image_parts expects a list of messages, got {type(messages).__name__}"
        )
    # An unknown/absent caller cannot carry image parts; degrade to the string
    # path rather than failing a chat turn over provider attribution.
    supports_parts = isinstance(caller, str) and caller in _IMAGE_PART_CALLERS

    out: list[dict] = []
    for msg in messages:
        if not isinstance(msg, dict):
            # Not ours to interpret — pass through untouched.
            out.append(msg)
            continue
        content = msg.get("content")
        if msg.get("role") != "user" or not isinstance(content, str):
            out.append(_copy_message(msg))
            continue
        if not _IMAGE_FENCE.search(content):
            out.append(_copy_message(msg))
            continue

        new_msg = _copy_message(msg)
        if supports_parts:
            parts = _part_content(content)
            # parts is never empty here: a fence always yields an image part
            # or the omission note.
            new_msg["content"] = parts
        else:
            new_msg["content"] = _string_content(content)
        out.append(new_msg)
    return out
