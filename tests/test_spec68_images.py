"""SPEC-68 §2.4 (feature 5) — ```image fences reach the model as image parts.

Plain suite: no GTK, no network, no provider. The filesystem boundary is the
only thing faked (real tiny PNGs in tmp_path), so the real
utils.image_paths.read_image_data_uri policy is exercised end to end.

Covers R-68-5 and R-68-6 plus the read_image_data_uri extraction contract and
the render/html.py delegate (display behavior must not drift).
"""

import os

import pytest

from agent.llm.convert import convert_messages_for_anthropic
from agent.llm.images import apply_image_parts
from render.html import _local_image_uri, render_document
from utils import image_paths
from utils.image_paths import read_image_data_uri

_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _png(directory, name="chart.png") -> str:
    path = os.path.join(str(directory), name)
    with open(path, "wb") as fh:
        fh.write(_PNG_BYTES)
    return path


def _user(content):
    return {"role": "user", "content": content}


# ── read_image_data_uri: the moved SPEC-20 policy ────────────────────────


class TestReadImageDataUri:
    def test_valid_png_returns_data_uri(self, tmp_path):
        path = _png(tmp_path)
        uri = read_image_data_uri(path)
        assert uri is not None
        assert uri.startswith("data:image/png;base64,")
        # exact payload, not just the prefix
        assert uri == "data:image/png;base64," + __import__("base64").b64encode(
            _PNG_BYTES
        ).decode("ascii")

    @pytest.mark.parametrize(
        "name,mime",
        [
            ("a.jpg", "image/jpeg"),
            ("a.jpeg", "image/jpeg"),
            ("a.gif", "image/gif"),
            ("a.webp", "image/webp"),
            ("b.PNG", "image/png"),  # extension is case-insensitive
        ],
    )
    def test_supported_extensions(self, tmp_path, name, mime):
        uri = read_image_data_uri(_png(tmp_path, name))
        assert uri is not None
        assert uri.startswith(f"data:{mime};base64,")

    def test_missing_file_returns_none(self, tmp_path):
        assert read_image_data_uri(str(tmp_path / "nope.png")) is None

    def test_empty_path_returns_none(self):
        assert read_image_data_uri("") is None

    def test_non_image_extension_returns_none(self, tmp_path):
        path = os.path.join(str(tmp_path), "notes.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("hi")
        assert read_image_data_uri(path) is None

    def test_directory_returns_none(self, tmp_path):
        assert read_image_data_uri(str(tmp_path)) is None

    def test_outside_allowed_roots_returns_none(self):
        # /etc/passwd exists, is a regular file, but is not an image and is
        # outside the roots either way; the refusal must be None, not a raise.
        assert read_image_data_uri("/etc/passwd") is None

    def test_symlink_escaping_roots_returns_none(self, tmp_path):
        link = str(tmp_path / "escape.png")
        try:
            os.symlink("/etc/shadow", link)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this filesystem")
        assert read_image_data_uri(link) is None

    def test_cap_is_eight_mib_by_default(self):
        assert image_paths._MAX_IMAGE_BYTES == 8 * 1024 * 1024

    def test_explicit_cap_rejects_oversized(self, tmp_path, monkeypatch):
        path = _png(tmp_path)
        assert read_image_data_uri(path, max_bytes=4) is None
        assert read_image_data_uri(path, max_bytes=len(_PNG_BYTES)) is not None

    def test_never_raises_on_garbage_type(self):
        # Rule 6/7: garbage in, None out — never a TypeError to the caller.
        assert read_image_data_uri(None) is None  # type: ignore[arg-type]
        assert read_image_data_uri(123) is None  # type: ignore[arg-type]


# ── render/html.py must still display images (delegate is live) ──────────


class TestRenderHtmlDelegate:
    def test_fence_still_renders_img(self, tmp_path):
        path = _png(tmp_path)
        out = render_document(f"```image\n{path}\n```")
        assert out.startswith('<img src="data:image/png;base64,')

    def test_delegate_returns_the_shared_uri(self, tmp_path):
        path = _png(tmp_path)
        assert _local_image_uri(path) == read_image_data_uri(path)

    def test_delegate_passes_its_module_cap_through(self, tmp_path, monkeypatch):
        """A broken delegate that ignored the passed cap would fail here."""
        import render.html as html_mod

        path = _png(tmp_path)
        monkeypatch.setattr(html_mod, "_MAX_IMAGE_BYTES", 4)
        assert html_mod._local_image_uri(path) is None
        assert read_image_data_uri(path) is not None  # shared default untouched


# ── apply_image_parts: OpenAI family ─────────────────────────────────────


class TestOpenAIShape:
    @pytest.mark.parametrize("caller", ["openai", "openrouter", "zai"])
    def test_fence_becomes_image_part(self, tmp_path, caller):
        path = _png(tmp_path)
        uri = read_image_data_uri(path)
        out = apply_image_parts([_user(f"see:\n```image\n{path}\n```")], caller)
        assert len(out) == 1
        parts = out[0]["content"]
        assert isinstance(parts, list)
        assert {"type": "image_url", "image_url": {"url": uri}} in parts

    def test_anthropic_gets_the_same_openai_shape(self, tmp_path):
        """This module NEVER emits Anthropic blocks — convert.py maps them."""
        path = _png(tmp_path)
        out = apply_image_parts([_user(f"```image\n{path}\n```")], "anthropic")
        parts = out[0]["content"]
        assert isinstance(parts, list)
        assert parts[0]["type"] == "image_url"
        assert "image_url" in parts[0]
        assert parts[0]["type"] != "image"

    def test_surrounding_text_is_preserved_in_order(self, tmp_path):
        path = _png(tmp_path)
        out = apply_image_parts(
            [_user(f"before\n```image\n{path}\n```\nafter")], "openai"
        )
        parts = out[0]["content"]
        assert [p["type"] for p in parts] == ["text", "image_url", "text"]
        assert parts[0]["text"] == "before\n"
        assert parts[2]["text"] == "\nafter"

    def test_four_images_allowed_fifth_omitted(self, tmp_path):
        paths = [_png(tmp_path, f"i{n}.png") for n in range(5)]
        content = "".join(f"```image\n{p}\n```\n" for p in paths)
        parts = apply_image_parts([_user(content)], "openai")[0]["content"]
        image_parts = [p for p in parts if p.get("type") == "image_url"]
        assert len(image_parts) == 4
        assert "[image omitted]" in "".join(
            p.get("text", "") for p in parts if p.get("type") == "text"
        )

    def test_unreadable_path_becomes_omission_note(self, tmp_path):
        missing = str(tmp_path / "ghost.png")
        parts = apply_image_parts([_user(f"```image\n{missing}\n```")], "openai")[
            0
        ]["content"]
        assert isinstance(parts, list)
        assert all(p.get("type") == "text" for p in parts)
        assert "[image omitted]" in "".join(p["text"] for p in parts)

    def test_attached_spacing_and_crlf_and_case(self, tmp_path):
        path = _png(tmp_path)
        for content in (
            f"```image   \n{path}\n```",
            f"```image\r\n{path}\r\n```",
            f"```IMAGE\n{path}\n```",
            f"```Image\t\n{path}\n```",
        ):
            parts = apply_image_parts([_user(content)], "openai")[0]["content"]
            assert any(p.get("type") == "image_url" for p in parts), content


# ── apply_image_parts: string-only callers ──────────────────────────────


class TestStringOnlyCallers:
    @pytest.mark.parametrize("caller", ["minimax", "", "some-unknown-caller"])
    def test_fence_replaced_by_note_and_content_stays_str(self, tmp_path, caller):
        path = _png(tmp_path)
        out = apply_image_parts([_user(f"see:\n```image\n{path}\n```")], caller)
        content = out[0]["content"]
        assert isinstance(content, str)
        assert "[image omitted]" in content
        assert path not in content
        assert "```" not in content

    def test_text_around_the_fence_survives(self, tmp_path):
        path = _png(tmp_path)
        content = apply_image_parts(
            [_user(f"before\n```image\n{path}\n```\nafter")], "minimax"
        )[0]["content"]
        assert content.startswith("before\n")
        assert content.endswith("\nafter")


# ── passthrough + non-mutation ──────────────────────────────────────────


class TestPassthroughAndPurity:
    def test_no_fence_user_message_is_copied_unchanged(self):
        msgs = [_user("plain words")]
        out = apply_image_parts(msgs, "openai")
        assert out[0]["content"] == "plain words"
        assert out[0] is not msgs[0]

    def test_non_user_roles_pass_through(self, tmp_path):
        path = _png(tmp_path)
        msgs = [
            {"role": "system", "content": f"```image\n{path}\n```"},
            {"role": "assistant", "content": f"```image\n{path}\n```"},
        ]
        out = apply_image_parts(msgs, "openai")
        assert out[0]["content"] == msgs[0]["content"]
        assert isinstance(out[1]["content"], str)
        assert out[1]["content"].startswith("```image")

    def test_list_content_is_copied_unchanged(self):
        msgs = [
            _user([{"type": "text", "text": "already a list"}]),
        ]
        out = apply_image_parts(msgs, "openai")
        assert out[0]["content"] == [{"type": "text", "text": "already a list"}]
        assert out[0]["content"] is not msgs[0]["content"]

    def test_input_list_and_messages_are_not_mutated(self, tmp_path):
        path = _png(tmp_path)
        original = [_user(f"```image\n{path}\n```")]
        snapshot = [dict(m) for m in original]
        out = apply_image_parts(original, "openai")
        assert original == snapshot  # content still the original str
        assert isinstance(original[0]["content"], str)
        assert isinstance(out[0]["content"], list)
        assert out is not original

    def test_non_dict_message_passes_through(self):
        out = apply_image_parts(["not-a-message"], "openai")  # type: ignore[list-item]
        assert out == ["not-a-message"]

    def test_non_list_input_raises_value_error(self):
        with pytest.raises(ValueError):
            apply_image_parts("nope", "openai")  # type: ignore[arg-type]


# ── convert_messages_for_anthropic: list content → blocks (R-68-6) ──────


class TestAnthropicConvert:
    def test_text_part_maps_to_text_block(self):
        out = convert_messages_for_anthropic(
            [_user([{"type": "text", "text": "hello"}])]
        )
        assert out == [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]

    def test_image_part_maps_to_base64_image_block(self):
        url = "data:image/png;base64,QUJD"
        out = convert_messages_for_anthropic(
            [_user([{"type": "image_url", "image_url": {"url": url}}])]
        )
        assert out == [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": "QUJD",
                        },
                    }
                ],
            }
        ]

    def test_mixed_parts_keep_order(self):
        url = "data:image/jpeg;base64,QQ=="
        out = convert_messages_for_anthropic(
            [
                _user(
                    [
                        {"type": "text", "text": "look"},
                        {"type": "image_url", "image_url": {"url": url}},
                        {"type": "text", "text": "done"},
                    ]
                )
            ]
        )
        assert [b["type"] for b in out[0]["content"]] == ["text", "image", "text"]

    def test_non_matching_parts_are_skipped(self):
        out = convert_messages_for_anthropic(
            [
                _user(
                    [
                        {"type": "text", "text": "kept"},
                        {"type": "image_url", "image_url": {"url": "https://x/i.png"}},
                        {"type": "image_url", "image_url": {"url": "data:image/png"}},
                        {"type": "input_audio", "input_audio": {}},
                        "not-a-dict",
                    ]
                )
            ]
        )
        assert out == [{"role": "user", "content": [{"type": "text", "text": "kept"}]}]

    def test_no_viable_block_becomes_empty_content(self):
        out = convert_messages_for_anthropic(
            [_user([{"type": "image_url", "image_url": {"url": "http://x/i.png"}}])]
        )
        assert out == [{"role": "user", "content": ""}]

    def test_empty_list_becomes_empty_content(self):
        out = convert_messages_for_anthropic([_user([])])
        assert out == [{"role": "user", "content": ""}]

    def test_str_content_still_passes_through_unchanged(self):
        msg = _user("plain")
        out = convert_messages_for_anthropic([msg])
        assert out == [{"role": "user", "content": "plain"}]

    def test_end_to_end_fence_to_anthropic_block(self, tmp_path):
        """The real path: fence → apply_image_parts → convert → image block."""
        path = _png(tmp_path)
        wire = apply_image_parts([_user(f"```image\n{path}\n```")], "anthropic")
        out = convert_messages_for_anthropic(wire)
        blocks = out[0]["content"]
        assert blocks[0] == {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": read_image_data_uri(path).split(",", 1)[1],
            },
        }
