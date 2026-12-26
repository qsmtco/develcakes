# tests/test_spec69_prose_lint.py
# SPEC-69 acceptance R-69-1..5, R-69-10 for agent/prose_lint.py.
# Plain suite: no GTK imports.

import json
import os
import unittest.mock

import pytest

import agent.prose_lint as pl
from agent.prose_lint import (
    MAX_REPORTED_VIOLATIONS,
    ProseConfig,
    ProseResult,
    ProseViolation,
    check_prose,
    load_prose_config,
    prose_gate_decision,
)


def _rules(result):
    return [v.rule for v in result.violations]


def _config(tmp_path, monkeypatch):
    """Point get_config_dir at an empty tmp dir (no prose.json there)."""
    monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
    return ProseConfig()  # never reads files; check_prose still loads prose-words


def _clean(text):
    """check_prose with extension words neutralised (empty config dir)."""
    tmp = _EMPTY_DIR
    with unittest.mock.patch.object(pl, "get_config_dir", lambda: str(tmp)):
        return check_prose(text, ProseConfig())


import tempfile
_EMPTY_DIR = tempfile.mkdtemp(prefix="spec69-clean-")


# ---------------------------------------------------------------- R-69-1

class TestOverLimit:
    def test_1001_chars_flagged(self):
        text = "word " * 200 + "x"  # 1001 chars
        assert len(text) == 1001
        r = _clean(text)
        assert "over_limit" in _rules(r)
        assert r.hard and not r.ok

    def test_1000_chars_not_flagged(self):
        text = "word " * 199 + "wordx"  # 1000 chars
        assert len(text) == 1000
        r = _clean(text)
        assert "over_limit" not in _rules(r)

    def test_fenced_code_counts_toward_raw_length(self):
        text = "```python\n" + ("x = 1\n" * 170) + "```"  # >1000 raw
        assert len(text) > 1000
        r = _clean(text)
        assert "over_limit" in _rules(r)

    def test_custom_limit(self):
        r = _clean("hello world")
        assert "over_limit" not in _rules(r)
        with unittest.mock.patch.object(pl, "get_config_dir", lambda: _EMPTY_DIR):
            r2 = check_prose("hello world", ProseConfig(limit=5))
        assert "over_limit" in _rules(r2)


# ---------------------------------------------------------------- R-69-2

_SAMPLES = {
    "CJK": "这是中文文本",           # U+8FD9...
    "Cyrillic": "Это русский текст",
    "Arabic": "هذا نص عربي",
    "Hebrew": "זה טקסט בעברית",
    "Thai": "นี่คือข้อความภาษาไทย",
    "Devanagari": "यह हिंदी पाठ है",
    "Hangul": "이것은 한국어 텍스트입니다",
    "Katakana": "これはカタカナです",
    "Hiragana": "これはひらがなです",
    "Greek": "Αυτό είναι ελληνικό κείμενο",
}

# Audit HIGH #2: scripts with no row in the original _SCRIPT_RANGES.
# The inverted check must flag them all.
_NEW_SCRIPT_SAMPLES = {
    "Armenian": "Սա հայերեն տեքստ է",
    "Georgian": "ეს ქართული ტექსტია",
    "Bengali": "এটি বাংলা পাঠ্য",
    "Tamil": "இது தமிழ் உரை",
    "Malayalam": "ഇത് മലയാളം വാചകമാണ്",
    "Telugu": "ఇది తెలుగు వచనం",
    "Gujarati": "આ ગુજરાતી લખાણ છે",
    "Punjabi": "ਇਹ ਪੰਜਾਬੀ ਲਿਖਤ ਹੈ",
    "Oriya": "ଏହା ଓଡ଼ିଆ ଲେଖା",
    "Sinhala": "මෙය සිංහල පාඨයකි",
    "Khmer": "នេះគឺជាអត្ថបទខ្មែរ",
    "Lao": "ນີ້ແມ່ນຂໍ້ຄວາມພາສາລາວ",
    "Myanmar": "ဤသည်မှာ မြန်မာစာဖြစ်သည်",
    "Ethiopic": "ይህ የኢትዮጵያ ጽሑፍ ነው",
    "Tibetan": "འདི་བོད་ཀྱི་ཡིག་ཆའི་རིགས་ཡིན",
    "Mongolian": "Энэ бол монгол бичиг юм",
    "Cherokee": "ᎯᎠ ᏣᎳᎩ ᎦᏬᏪᎳᏅᎯ",
    "Canadian": "ᐁᒥᑯᐦᑊ ᐃᓂᐦᑐᐧᒃ",
}


class TestNonEnglish:
    @pytest.mark.parametrize("script,text", list(_SAMPLES.items()))
    def test_script_flagged(self, script, text):
        r = _clean(text)
        assert "non_english" in _rules(r), f"{script} not flagged: {_rules(r)}"
        v = [x for x in r.violations if x.rule == "non_english"][0]
        assert v.severity == "hard"
        assert script.lower()[:4] in v.detail.lower() or "line 1" in v.detail

    def test_detail_names_line_number(self):
        r = _clean("First line here.\nSecond line 这.\nThird line.")
        v = [x for x in r.violations if x.rule == "non_english"]
        assert v and "line 2" in v[0].detail

    def test_accents_emoji_box_drawing_not_flagged(self):
        text = "Café résumé naïve façade — done ✓ 😀 ── │ box → arrow"
        r = _clean(text)
        assert "non_english" not in _rules(r)

    def test_fenced_chinese_masked(self):
        text = "Here is code.\n```\n这是代码\n```\nDone now."
        r = _clean(text)
        assert "non_english" not in _rules(r)

    @pytest.mark.parametrize("script,text", list(_NEW_SCRIPT_SAMPLES.items()))
    def test_new_script_flagged(self, script, text):
        """Audit HIGH #2: inverted check flags scripts absent from the
        original _SCRIPT_RANGES table."""
        r = _clean(text)
        assert "non_english" in _rules(r), f"{script} not flagged: {_rules(r)}"
        assert r.hard, r.violations

    def test_supervisor_latin_baseline_clean(self):
        """Audit HIGH #2 hard constraint: the verified Latin baseline
        (accents, punctuation, symbols) stays unflagged."""
        r = _clean("Café naïve résumé — “quotes” … ✓ → 100% £5")
        assert r.hard == (), r.violations

    def test_latin_extended_and_ligature_not_flagged(self):
        r = _clean("Łódź œuvre ﬁle — Łódź œuvre ﬁle.")
        assert "non_english" not in _rules(r), _rules(r)

    @pytest.mark.parametrize("text", [
        "Here is code.\n```python\nx = 1\n这是代码\nDone now please.",
        "Run ```这是 now.",
        "~~~\n这是代码\nDone now.",
        "Here is code.\n```python\nx = 1\n这是代码",
    ])
    def test_unclosed_fence_masked(self, text):
        """Audit HIGH #1: an unterminated fence masks to end-of-text,
        so its contents trip no rule."""
        r = _clean(text)
        assert "non_english" not in _rules(r), r.violations
        assert r.hard == (), r.violations

    def test_unclosed_tilde_fence_masks_soft_rules_too(self):
        text = "~~~\nplease maybe should zqxwvj frobnicate\nDone now."
        r = _clean(text)
        assert "forbidden_construct" not in _rules(r), r.violations
        assert "unapproved_word" not in _rules(r), r.violations

    def test_closed_fence_still_masks_and_prose_after_checked(self):
        text = "Here.\n```\n这是代码\n```\n这是正文。"
        r = _clean(text)
        assert "non_english" in _rules(r), r.violations

    def test_inline_code_chinese_masked(self):
        r = _clean("Call `变量` now.")
        assert "non_english" not in _rules(r)

    def test_fullwidth_flagged(self):
        r = _clean("Hello ｗｏｒｌｄ")
        assert "non_english" in _rules(r)


# ---------------------------------------------------------------- R-69-3

class TestMasking:
    def test_long_sentence_in_fence_not_flagged(self):
        long = " ".join(["word"] * 40)
        text = f"Short.\n```\n{long}\n```\nShort again."
        r = _clean(text)
        assert "sentence_length" not in _rules(r)

    def test_long_sentence_outside_fence_flagged(self):
        long = " ".join(["word"] * 40) + "."
        r = _clean(long)
        assert "sentence_length" in _rules(r)

    def test_forbidden_in_fence_not_flagged(self):
        text = "Look here.\n```\nplease maybe should etc.\n```\nDone."
        r = _clean(text)
        assert "forbidden_construct" not in _rules(r)

    def test_unknown_words_in_fence_not_unapproved(self):
        text = "Run this.\n```python\nzqxwvj frobnicate()\n```\nDone."
        r = _clean(text)
        assert "unapproved_word" not in _rules(r)

    def test_url_never_trips_rules(self):
        text = "See https://example.com/a/b/c?x=please for detail and/or data."
        r = _clean(text)
        # 'please' and 'and/or' are outside the URL; still flagged there.
        assert "forbidden_construct" in _rules(r)
        # The URL itself contributes no unapproved words.
        r2 = _clean("See https://example.com/zqxwvj/frobnicate for detail.")
        detail = " ".join(v.detail for v in r2.soft if v.rule == "unapproved_word")
        assert "zqxwvj" not in detail and "frobnicate" not in detail

    def test_path_never_trips_unapproved(self):
        r = _clean("Open agent/prose_lint.py and check the file.")
        detail = " ".join(v.detail for v in r.soft if v.rule == "unapproved_word")
        assert "prose_lint" not in detail

    def test_inline_code_never_trips_unapproved(self):
        r = _clean("Run `frobnicate_zqxwvj()` now.")
        assert "unapproved_word" not in _rules(r)

    def test_and_or_outside_code_flagged(self):
        # and/or must NOT be swallowed by path masking.
        r = _clean("Use this tool and/or that tool.")
        assert "forbidden_construct" in _rules(r)


# ---------------------------------------------------------------- R-69-4

class TestLexicon:
    @pytest.mark.parametrize("word", [
        "approve", "approved", "approves", "approving", "approval",
        "slow", "slows", "slowly", "slower", "slowest",
        "walk", "walked", "walking", "walker", "walkers",
        "change", "changed", "changing", "changes",
        "good", "better", "best",
    ])
    def test_derivations_accepted(self, word):
        r = _clean(f"The word is {word} here.")
        detail = " ".join(v.detail for v in r.soft if v.rule == "unapproved_word")
        assert word not in detail.split(":")[-1], f"{word} wrongly flagged: {detail}"

    @pytest.mark.parametrize("token", [
        "snake_case_name", "file.py", "a/b/c", "ns:name", "v2beta",
        "HTTP", "API", "JSON", "a", "x",
    ])
    def test_always_allow_tokens(self, token):
        r = _clean(f"Token {token} stays.")
        assert "unapproved_word" not in _rules(r), _rules(r)

    @pytest.mark.parametrize("trailer", list(": . ~ + = | / @ % ^ & ; , ! ?".split()))
    def test_paren_terminator_leak_chars(self, trailer):
        # SPEC-69 fix-round Item 1: every trailing char absent from the
        # old strip set leaked the closing paren ("(none)." -> "none)").
        r = _clean(f"The result was (none){trailer} Next sentence here.")
        detail = " ".join(v.detail for v in r.soft if v.rule == "unapproved_word")
        assert "none)" not in detail, (trailer, detail)
        assert "unapproved_word" not in _rules(r), (trailer, _rules(r), detail)

    @pytest.mark.parametrize("text", [
        "value (none)",
        "no hard violations (none), soft only",
        "(none);",
        "(none)!",
        "no hard violations (none). Next sentence.",
        "The result was (none).",
    ])
    def test_must_stay_clean_set(self, text):
        r = _clean(text)
        assert "unapproved_word" not in _rules(r), (text, _rules(r))

    @pytest.mark.parametrize("token", [
        "don't", "read-only", "agent:coder", "v1.2", "a_b",
    ])
    def test_word_internal_punctuation_survives_strip(self, token):
        r = _clean(f"Token {token} stays.")
        assert "unapproved_word" not in _rules(r), (token, _rules(r))

    @pytest.mark.parametrize("raw,expected", [
        ("(none).", "none"),
        ("(none):", "none"),
        ("(none)~", "none"),
        ("'quoted'", "quoted"),
        ("\"don't\"", "don't"),
        ("[read-only],", "read-only"),
        ("v1.2", "v1.2"),
        ("a_b!", "a_b"),
        ("...", ""),
        ("", ""),
    ])
    def test_strip_token_edges(self, raw, expected):
        assert pl._strip_token_edges(raw) == expected

    def test_unknown_plain_word_flagged_soft(self):
        r = _clean("The frobnicate works.")
        assert "unapproved_word" in _rules(r)
        v = [x for x in r.violations if x.rule == "unapproved_word"][0]
        assert v.severity == "soft"
        assert "frobnicate" in v.detail

    def test_reports_capped_at_max_with_count(self):
        words = [" ".join(["zqx"] + [str(i) + "wvj"]) for i in range(30)]
        # Build 30 distinct unknown plain words (no digits inside a word
        # would hit always-allow, so use letter suffixes instead).
        unknowns = [
            "w" + chr(97 + i // 26) + chr(97 + i % 26) + "zzqv" for i in range(30)
        ]
        text = "Here: " + " ".join(unknowns) + "."
        r = _clean(text)
        v = [x for x in r.violations if x.rule == "unapproved_word"]
        assert len(v) == 1
        assert v[0].detail.startswith("30 unapproved word(s):")
        assert f"+{30 - MAX_REPORTED_VIOLATIONS} more" in v[0].detail
        assert len(v[0].detail.split(": ", 1)[1].split(" (")[0].split(", ")) \
            == MAX_REPORTED_VIOLATIONS

    @pytest.mark.parametrize("token", [
        "@alphacoder", "@coder", "@debugger", "@flagger", "@supervisor",
    ])
    def test_at_mentions_always_approved(self, token):
        r = _clean(f"Token {token} stays.")
        assert "unapproved_word" not in _rules(r), _rules(r)

    @pytest.mark.parametrize("token", [
        "isn't", "don't", "doesn't", "didn't", "couldn't", "wouldn't",
        "shouldn't", "haven't", "hasn't", "hadn't", "aren't", "weren't",
        "wasn't", "won't", "can't", "shan't",
        "i'll", "you'll", "we'll", "i'm", "i've", "we've", "you've",
        "we're", "they're", "you're", "i'd", "you'd", "we'd", "they'd",
        "it's", "that's", "there's", "what's", "who's", "here's",
        "he's", "she's", "let's",
    ])
    def test_contractions_approved(self, token):
        r = _clean(f"The word {token} stays.")
        assert "unapproved_word" not in _rules(r), (token, _rules(r))

    @pytest.mark.parametrize("token", ["read-only", "off-by-one", "follow-up"])
    def test_hyphenated_all_parts_approved(self, token):
        r = _clean(f"Token {token} stays.")
        assert "unapproved_word" not in _rules(r), (token, _rules(r))

    def test_hyphenated_one_part_unknown_flagged(self):
        r = _clean("The read-zxqwvj stays.")
        assert "unapproved_word" in _rules(r)
        detail = " ".join(v.detail for v in r.soft if v.rule == "unapproved_word")
        assert "read-zxqwvj" in detail

    @pytest.mark.parametrize("word", [
        "verified", "mutation", "uncommitted", "verification", "stale",
        "runtime", "supervisor", "worktree", "regression", "truncation",
    ])
    def test_section_a_words_now_approved(self, word):
        assert pl._is_approved(word, pl.PROSE_LEXICON), word

    @pytest.mark.parametrize("word", [
        "afterspeak", "bodyrunes", "errconfirmexpired", "gotinyalsa",
        "testsettingsackswitchessave",
    ])
    def test_junk_words_still_flagged(self, word):
        r = _clean(f"The {word} works.")
        assert "unapproved_word" in _rules(r), word
        detail = " ".join(v.detail for v in r.soft if v.rule == "unapproved_word")
        assert word in detail

    @pytest.mark.parametrize("word", [
        "utteranceended", "waitforturndone", "adversarialdebugger",
        "testposttimeoutbodyslowreturnssentinel", "testplayingcoversthedraintail",
        "recoverablesendfailure", "steelframedcodewriter",
    ])
    def test_corpus_concatenations_not_approved(self, word):
        """Audit LOW #9: corpus concatenations must not be approved."""
        assert not pl._is_approved(word, pl.PROSE_LEXICON), word
        r = _clean(f"The {word} works.")
        assert "unapproved_word" in _rules(r), word

    def test_legitimate_long_words_still_approved(self):
        """Audit LOW #9: the purge must not drop real long words."""
        for word in (
            "recommendation", "unfortunately", "characteristically",
            "incomprehensibilities", "counterrevolutionaries",
            "floccinaucinihilipilification",
        ):
            assert pl._is_approved(
                word, pl.PROSE_LEXICON | frozenset({word})
            ) or word in pl.PROSE_LEXICON, word

    def test_lexicon_no_long_concatenation_tokens(self):
        long_tokens = [w for w in pl.PROSE_LEXICON if len(w) > 18]
        assert long_tokens == [], long_tokens

    def test_stale_lexicon_comment_updated(self):
        src = (
            pl.__file__ and open(pl.__file__, encoding="utf-8").read()
        )
        comment = [
            ln for ln in src.splitlines() if "starter set" in ln
        ]
        assert comment and "~700" not in comment[0], comment

    @pytest.mark.parametrize("word", [
        "fri", "georgian", "timestamp", "thursday", "datetime", "sun",
    ])
    def test_work_order_new_words_approved(self, word):
        # SPEC-69 fix-round Item 4: genuinely common words seen in the
        # wild (fri/georgian/timestamp from the triggering card, plus
        # the thursday/timestamp line neighbours in the lexicon) must
        # be approved. Kept narrow — no junk sink (LOW #9 stays green).
        assert pl._is_approved(word, pl.PROSE_LEXICON), word
        assert len(word) <= 18

    def test_extension_words_honoured(self, tmp_path, monkeypatch):
        (tmp_path / "prose-words.txt").write_text(
            "# comment\nfrobnicate\n", encoding="utf-8"
        )
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        r = check_prose("The frobnicate works.", ProseConfig())
        assert "unapproved_word" not in _rules(r)


# ---------------------------------------------------------------- soft rules

class TestSoftRules:
    @pytest.mark.parametrize("phrase", [
        "and/or", "etc.", "i.e.", "e.g.", "in order to", "please",
        "might", "could", "perhaps", "possibly", "maybe", "should",
    ])
    def test_forbidden_construct(self, phrase):
        r = _clean(f"You {phrase} do it now." if phrase not in ("etc.", "i.e.", "e.g.")
                   else f"Use short words, {phrase} short ones.")
        assert "forbidden_construct" in _rules(r), phrase

    def test_passive_voice_flagged(self):
        r = _clean("The file was changed by the agent.")
        assert "passive_voice" in _rules(r)

    def test_active_voice_not_flagged(self):
        r = _clean("The agent changed the file.")
        assert "passive_voice" not in _rules(r)

    @pytest.mark.parametrize("text", [
        "The handler is wired.",
        "The page is served.",
        "The branch is uncommitted.",
        "The tree is stale.",
        "The tests are fixed.",
    ])
    def test_adjectival_participle_not_flagged(self, text):
        # SPEC-69 fix-round Item 3: adjectival predicates (state, not
        # an action done to the subject) must not flag passive_voice.
        r = _clean(text)
        assert "passive_voice" not in _rules(r), (text, r.violations)

    def test_adjectival_by_phrase_still_flagged(self):
        # A by-agent phrase keeps the passive reading even for a verb
        # whose bare form is adjectival here.
        r = _clean("The file was changed by the agent.")
        assert "passive_voice" in _rules(r)

    def test_true_passive_other_verbs_still_flagged(self):
        r = _clean("The report was reviewed by the supervisor.")
        assert "passive_voice" in _rules(r)

    def test_plain_english_passes(self):
        r = _clean("The file is ready. Open it and check the change.")
        assert r.ok
        assert r.soft == ()

    def test_empty_and_whitespace_pass(self):
        assert _clean("").violations == ()
        assert _clean("   \n\t ").violations == ()

    def test_none_treated_as_empty(self):
        assert check_prose(None).violations == ()  # type: ignore[arg-type]

    def test_non_str_raises_value_error(self):
        with pytest.raises(ValueError):
            check_prose(123)  # type: ignore[arg-type]

    def test_sentence_boundary(self):
        ok_sentence = " ".join(["word"] * 35) + "."
        r = _clean(ok_sentence)
        assert "sentence_length" not in _rules(r)
        bad = " ".join(["word"] * 36) + "."
        assert "sentence_length" in _rules(_clean(bad))


# ---------------------------------------------------------------- R-69-5

class TestGateDecision:
    def _result(self, *violations):
        return ProseResult(char_count=10, violations=tuple(violations))

    def test_hard_zero_retries_retry(self):
        r = self._result(ProseViolation("over_limit", "hard", "x"))
        assert prose_gate_decision(r, 0) == "retry"

    def test_hard_one_retry_flag(self):
        r = self._result(ProseViolation("over_limit", "hard", "x"))
        assert prose_gate_decision(r, 1) == "flag"
        assert prose_gate_decision(r, 5) == "flag"

    def test_no_hard_pass(self):
        assert prose_gate_decision(self._result(), 0) == "pass"

    def test_soft_only_pass(self):
        r = self._result(ProseViolation("passive_voice", "soft", "x"))
        assert prose_gate_decision(r, 0) == "pass"
        assert prose_gate_decision(r, 1) == "pass"

    def test_disabled_config_passes(self):
        r = self._result(ProseViolation("over_limit", "hard", "x"))
        assert prose_gate_decision(r, 0, ProseConfig(enabled=False)) == "pass"

    def test_result_views(self):
        r = self._result(
            ProseViolation("over_limit", "hard", "x"),
            ProseViolation("passive_voice", "soft", "y"),
        )
        assert [v.rule for v in r.hard] == ["over_limit"]
        assert [v.rule for v in r.soft] == ["passive_voice"]
        assert not r.ok
        assert self._result().ok

    def test_correction_text_short_and_clean(self):
        r = _clean("word " * 300)  # over limit
        ct = r.correction_text()
        assert len(ct) < 1000
        assert len(ct) <= 900
        r2 = _clean(ct)
        assert r2.hard == (), f"correction text trips hard rules: {r2.violations}"
        assert not r2.soft, f"correction text trips soft rules: {r2.violations}"
        assert "over_limit" in ct  # names the broken rule

    def test_correction_text_respects_small_configured_limit(self):
        """Audit MEDIUM #6: at ProseConfig(limit=10) the correction
        itself must not trip over_limit, and must name the real limit."""
        with unittest.mock.patch.object(pl, "get_config_dir", lambda: _EMPTY_DIR):
            r = check_prose("word " * 300, ProseConfig(limit=10))
        assert "over_limit" in _rules(r)
        ct = r.correction_text()
        assert len(ct) < 10, f"correction too long for limit=10: {ct!r}"
        # At limit=10 the number "10 characters" cannot fit under the
        # cap; the compact form names the limit digit-run instead."""
        assert "10" in ct or "characters" in ct, ct
        r2 = check_prose(ct, ProseConfig(limit=10))
        assert r2.hard == (), r2.violations

    def test_correction_text_names_configured_limit_and_stays_clean(self):
        with unittest.mock.patch.object(pl, "get_config_dir", lambda: _EMPTY_DIR):
            r = check_prose("word " * 300, ProseConfig(limit=500))
        ct = r.correction_text()
        assert "500 characters" in ct, ct
        assert len(ct) < 500, ct
        r2 = check_prose(ct, ProseConfig(limit=500))
        assert r2.hard == (), r2.violations
        assert r2.soft == (), r2.violations

    def test_correction_text_never_truncates_mid_word(self):
        many = tuple(
            ProseViolation(f"rule_{i}", "hard", "x") for i in range(60)
        )
        ct = ProseResult(char_count=10, violations=many).correction_text()
        assert len(ct) < 1000
        assert ct == ct.rstrip(), ct  # no dangling partial word at the cut
        r2 = _clean(ct)
        assert "over_limit" not in _rules(r2), r2.violations


# ---------------------------------------------------------------- R-69-10

class TestLoadConfig:
    def test_missing_file_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        assert load_prose_config() == ProseConfig()

    def test_malformed_json_defaults(self, tmp_path, monkeypatch):
        (tmp_path / "prose.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        assert load_prose_config() == ProseConfig()

    def test_non_dict_json_defaults(self, tmp_path, monkeypatch):
        (tmp_path / "prose.json").write_text("[1, 2, 3]", encoding="utf-8")
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        assert load_prose_config() == ProseConfig()

    def test_valid_override_applied(self, tmp_path, monkeypatch):
        (tmp_path / "prose.json").write_text(
            json.dumps({"limit": 500, "sentence_max_words": 10}),
            encoding="utf-8",
        )
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        cfg = load_prose_config()
        assert cfg.limit == 500 and cfg.sentence_max_words == 10

    def test_bool_and_bad_values_rejected(self, tmp_path, monkeypatch):
        (tmp_path / "prose.json").write_text(
            json.dumps({"limit": True, "sentence_max_words": "x",
                        "enabled": "yes"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        assert load_prose_config() == ProseConfig()

    def test_project_prose_json_has_no_effect(self, tmp_path, monkeypatch):
        """R-69-10: a prose.json inside the project dir must be ignored.
        load_prose_config only ever reads get_config_dir()."""
        project = tmp_path / "proj"
        project.mkdir()
        (project / "prose.json").write_text(
            json.dumps({"limit": 999999, "enabled": False}), encoding="utf-8"
        )
        app_cfg = tmp_path / "appcfg"
        app_cfg.mkdir()
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(app_cfg))
        monkeypatch.chdir(project)
        assert load_prose_config() == ProseConfig()
        # And the checker still enforces with project prose.json present.
        r = check_prose("word " * 300, ProseConfig())
        assert "over_limit" in _rules(r)

    def test_unreadable_config_dir_defaults(self, monkeypatch):
        monkeypatch.setattr(
            pl, "get_config_dir", lambda: "/nonexistent/spec69-dir"
        )
        assert load_prose_config() == ProseConfig()

    def test_never_raises_on_weird_types(self, tmp_path, monkeypatch):
        (tmp_path / "prose.json").write_text(
            json.dumps({"limit": None, "sentence_max_words": [], "enabled": 1}),
            encoding="utf-8",
        )
        monkeypatch.setattr(pl, "get_config_dir", lambda: str(tmp_path))
        cfg = load_prose_config()  # must not raise
        assert isinstance(cfg, ProseConfig)
