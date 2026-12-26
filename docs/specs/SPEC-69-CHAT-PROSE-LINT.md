# SPEC-69: Chat Prose Lint (controlled English + length gate)

**Date:** 2026-11-29
**Author:** Supervisor
**Status:** Draft — for implementation
**Implements:** PM directive 2026-11-29 (STE-100-inspired controlled English for agent chat output, programmatically enforced)
**Depends on:** nothing blocking. Reuses the SPEC-66 enforcement posture (Fix 11 content-hash cache, Fix 12 "quality control, not a security control") and the runtime's existing correction-injection seam.
**Target branch:** main
**Spec authoring prompt:** `.crabcakes/prompts/steelFramedSpecWriter.md`

> Architecture compliance: the checker is a pure stdlib module under `agent/` with no GTK, no network, and no subprocess. It is NOT wired into `agent/enforcement.py`'s tool tiers — those gate file writes; this gates chat prose. The runtime seam reuses `_pending_stuck_messages` (the existing transient-correction channel) and `_terminate_turn`/`TurnResult` (the single terminal transition). No new agent tool, no new approval surface, no new subprocess.

---

## DISCOVERY

- Read `agent/runtime.py`:
  - `_run_loop` text-only completion branch: `final_turn_text` is assembled at `:2607-2611` (joined `turn_text_segments` + `text_content`) and handed to `self._terminate_turn(TurnResult(status=COMPLETED, text=final_turn_text, metadata=completed_meta))` at `:2617-2623`. **This is the primary gate seam.**
  - A second COMPLETED path exists for the empty-post-tool follow-up (`:2455-2459`, `text=combined_text`) and a third for the hard-cap/judge close (`:4149-4156`, `text=final_text`). **All three deliver text to the user and must pass the gate.**
  - `_pending_stuck_messages` is a session-keyed `dict[str, list[str]]` (`:727`), appended via `setdefault(...).append(...)` at `:2208` (the SPEC-60 iteration nudge), and **popped + injected as a transient user message in `_call_llm_once` at `:3662-3680`** (after the system prompt, before the history). This is the correction channel; no new injection machinery is needed.
  - `_terminate_turn` (`:891`) is the single terminal transition; it rejects duplicate terminals and records `self._turn_results[state_key]`. A prose retry must NOT call it — it must `continue` the loop so the next iteration produces a new terminal.
  - `TurnResult` (`:182-211`) carries `metadata: dict`; `completed_meta` already gains `output_truncated` (`:2615-2616`). Prose violations ride the same dict.
  - `_dispatch_enforcement_status` (`:880-889`) exists for **tool** enforcement checks; it is not the chat-prose surface (see §2.4 for the card path instead).
- Read `agent/enforcement.py`: `check()` (`:2428`) returns early unless `tool_name in ("write_file", "edit_file")` (`:2455`) — **tool tiers never see chat prose**, confirming this spec must NOT extend them. `_check_lint` (`:2284`) and `SYNTAX_CHECKERS` (`:78`) are file-tier only.
- Read `utils/spellcheck.py`: an `enchant-2` subprocess wrapper with a 5 s timeout. **Decision: NOT reused.** English detection must be deterministic, dependency-free, and must never spawn a subprocess on the chat path; a codepoint-script scan is sufficient and testable.
- Read `utils/block_parser.py`: `_extract_fenced_code_blocks` (`:71`) returns code segments — reusable for masking fenced code out of prose checks.
- Read `utils/config.py`: `get_config_dir()` (`:15`) — the app-owned config root for the optional override file.
- Read `ui/handlers/feed_handler.py`: `add_card()` / `on_filesystem_event(card_data: FeedCardData)` (`:868`, `:899`) — the card surface.
- Read `ui/window.py`: `self._agent_runtime_handler.set_feed_handler(self._feed_handler)` (`:739`) — ARH already holds the feed handler, so a prose card needs no new wiring.
- Read `render/feed_html.py`: `_TYPE_ICONS` (`:242`) includes `agent_action`; `_MONO_TYPES` (`:236`) — an `agent_action` card is an established card type.
- Architecture owners: prose policy is **app-owned**, not project-supplied. Rationale: the PM's ruling is a global output posture; a cloned repository must not be able to switch the chat prose gate off or raise the limit. (Contrast: `enforcement.json` is project-supplied and is explicitly a quality control per Fix 12.)

---

## 1. Overview

### Problem

Agent chat output is unconstrained prose. The PM wants controlled English (STE-100-inspired), English-only, and a hard 1,000-character ceiling per reply — enforced by code, not requested in a prompt.

### Solution summary

1. `agent/prose_lint.py` — a pure checker returning a structured result with two severity classes:
   - **hard**: `over_limit` (>1000 chars) and `non_english` (non-Latin script present). These trigger one retry, then a flag.
   - **soft**: sentence length, forbidden constructs, passive voice, unapproved vocabulary. Card-flagged only; the text lands.
2. `agent/prose_lint.py` also exposes `prose_gate_decision(...)` — the pure retry/flag decision, testable without a runtime.
3. `agent/runtime.py` — the three text-delivering COMPLETED paths call the gate before `_terminate_turn`; a hard violation on the first attempt injects a correction through `_pending_stuck_messages` and `continue`s the loop (one retry per turn).
4. `ui/handlers/agent_runtime_handler.py` — posts an `agent_action` feed card when the delivered text carries violations.

### Scope

| In | Out |
|---|---|
| Final delivered chat text of one turn | Mid-stream deltas (see §7 streaming note) |
| Hard: ≤1000 chars, English-only | Agent-written files (`.md`) — later phase |
| Soft: sentence length, forbidden constructs, passive, vocabulary | Tool results, tool-call arguments, feed-card bodies |
| One retry per turn, then flag | Truncation of over-limit text (PM ruling: **flag, do not truncate**) |
| App-owned config with defaults | Project-supplied config (a repo must not disable the gate) |
| An own-authored, generous lexicon | The official ASD-STE100 word list (copyrighted; not shipped) |

### PM rulings (2026-11-29, binding)

1. **≤1,000 characters per output, reset every turn.** Applies to the current (final delivered) output.
2. **Failure ladder: retry, then flag.** No truncation, no turn drop.
3. **Style rules are card-flagged** (advisory); they never block delivery.
4. **Own-authored vocabulary, deliberately larger than STE-100** ("STE may be too constrictive").
5. **Chat only for now**; files may follow later.

---

## 2. Changes by file

### 2.1 `agent/prose_lint.py` — new (the checker)

Stdlib only (`re`, `unicodedata`, `dataclasses`, `json`, `os`). No GTK, no network, no subprocess.

```python
# agent/prose_lint.py
"""Chat prose lint: controlled English + length gate (SPEC-69).

Pure functions. No GTK, no network, no subprocess. App-owned policy:
defaults live here; an optional override file may change limits and
extend the lexicon, but no project-supplied file is consulted.
"""

HARD_LIMIT_CHARS = 1000
SENTENCE_MAX_WORDS = 35
MAX_REPORTED_VIOLATIONS = 12


@dataclasses.dataclass(frozen=True)
class ProseViolation:
    rule: str          # "over_limit" | "non_english" | "sentence_length" | ...
    severity: str      # "hard" | "soft"
    detail: str        # one short human-readable line


@dataclasses.dataclass(frozen=True)
class ProseResult:
    char_count: int
    violations: tuple[ProseViolation, ...]

    @property
    def hard(self) -> tuple[ProseViolation, ...]: ...
    @property
    def soft(self) -> tuple[ProseViolation, ...]: ...
    @property
    def ok(self) -> bool: ...          # no HARD violations
    def correction_text(self) -> str: ...   # the retry message, itself rule-compliant


def check_prose(text: str, config: "ProseConfig | None" = None) -> ProseResult: ...
```

**Rule implementations (all deterministic):**

| Rule | Severity | Mechanism |
|---|---|---|
| `over_limit` | hard | `len(text) > config.limit` — raw length of the delivered output, including fenced code (see §7 open question) |
| `non_english` | hard | any codepoint in a non-Latin script range. Ranges to cover (verify each against `unicodedata` at implementation time): CJK Unified (`4E00–9FFF`, `3400–4DBF`), CJK ext-A/B, Hiragana (`3040–309F`), Katakana (`30A0–30FF`), Hangul (`AC00–D7AF`, `1100–11FF`), Cyrillic (`0400–04FF`), Greek (`0370–03FF`), Arabic (`0600–06FF`), Hebrew (`0590–05FF`), Thai, Devanagari, and fullwidth forms (`FF00–FFEF`). Detail names the script and the first offending line number. |
| `sentence_length` | soft | split on `.?!` boundaries; flag sentences with >`SENTENCE_MAX_WORDS` words |
| `forbidden_construct` | soft | literal/word-boundary list: `and/or`, `etc.`, `i.e.`, `e.g.`, `in order to`, `please`, `might`, `could`, `perhaps`, `possibly`, `maybe`, `should` (procedure-voice hedges) |
| `passive_voice` | soft | conservative `\b(is|are|was|were|be|been|being)\s+\w+ed\b` — deliberately narrow; noisy matches are a tuning item, not a blocker |
| `unapproved_word` | soft | token not in the lexicon and not covered by the derivation/allow rules below |

**Masking before every rule except `over_limit`:** fenced code blocks (`utils.block_parser._extract_fenced_code_blocks` or an equivalent local regex — verify the helper's contract before importing it), inline code spans, URLs, and file paths are replaced with a same-length placeholder so they neither trip rules nor shift offsets.

**Lexicon (own-authored, generous — ruling 4):**

- `PROSE_LEXICON: frozenset[str]` — a starter set of common English words (~600–900), authored in-repo. NOT the ASD-STE100 list.
- Derivation allowance: an unknown token is accepted when stripping a suffix in `("-s", "-es", "-ed", "-ing", "-ly", "-er", "-est")` yields a lexicon root.
- Always-allow tokens: backticked spans, anything containing `_`, `.`, `/`, `:`, or a digit (identifiers, paths, versions), ALL-CAPS runs ≤6 chars (acronyms), and single characters.
- Extension file (optional): `<get_config_dir()>/prose-words.txt`, one word per line, `#` comments. Unreadable/missing → no extension. **App-owned: never read from the project.**
- `unapproved_word` reports at most `MAX_REPORTED_VIOLATIONS` entries; the detail summarises the count so a card stays readable.

**Config:**

```python
@dataclasses.dataclass(frozen=True)
class ProseConfig:
    limit: int = HARD_LIMIT_CHARS
    sentence_max_words: int = SENTENCE_MAX_WORDS
    enabled: bool = True


def load_prose_config() -> ProseConfig:
    """Defaults, plus an optional <get_config_dir()>/prose.json override.
    Missing/unreadable/malformed -> defaults. Never raises."""
```

### 2.2 `agent/prose_lint.py` — the gate decision (pure)

```python
def prose_gate_decision(result: ProseResult, retries_used: int,
                        config: ProseConfig | None = None) -> str:
    """Return "pass" | "retry" | "flag".

    - no hard violations                    -> "pass"
    - hard violations and retries_used == 0 -> "retry"
    - hard violations and retries_used >= 1 -> "flag"
    Soft violations never change the decision."""
```

The runtime owns the retry counter and the injection; this function owns the policy. This split is what makes the ladder testable without a runtime.

### 2.3 `agent/runtime.py` — the seam

**State:** `self._prose_retries: dict[str, int] = {}` next to `_pending_stuck_messages` (`:727`). Reset at `_run_loop` entry (`self._prose_retries.pop(session_key, None)`) so the budget is **per turn** (ruling 1).

**Gate helper** (new method, thin — all policy lives in `prose_lint`):

```python
def _prose_gate(self, session_key: str, text: str, meta: dict) -> tuple[str, bool]:
    """Return (final_text, should_retry).

    Runs check_prose + prose_gate_decision. On "retry" appends
    result.correction_text() to _pending_stuck_messages and returns
    should_retry=True. On "flag" records violations in meta. Never raises:
    a checker exception logs and returns (text, False) — the gate must
    never be able to lose a turn."""
```

**Call sites — all three text-delivering COMPLETED paths**, each immediately before `_terminate_turn`:
1. `:2617` text-only completion — `final_turn_text` through the gate; on `should_retry` increment `self._prose_retries[session_key]` and `continue` the loop (**do not call `_terminate_turn`**).
2. `:2455` empty-post-tool follow-up — same gate on `combined_text`; a retry here `continue`s (the loop already supports it).
3. `:4149` hard-cap/judge close — gate `final_text`. **No retry from this path** (the loop is closing by design): record violations as a flag and deliver.

**On the retried iteration:** the delivered text must be the **corrected reply only** — the superseded segments must not be re-joined into the final answer. The implementer MUST read the `turn_text_segments` accumulation and the assistant-message persistence around `:2607` and `:2427-2459` and report exactly how the superseded text is excluded from (a) the final delivered text and (b) the persisted final assistant message. If the loop cannot suppress an already-persisted segment without breaking `normalize_tool_history` pairing, **stop and report it rather than inventing a mechanism**.

**Metadata:** on `"flag"`, `meta["prose_violations"] = [v.rule for v in result.violations]` and `meta["prose_char_count"] = result.char_count`. Soft-only results also record (ruling 3: card-flagged).

**Streaming note (documented limitation, not a defect):** text may already have been streamed to the surface via `on_text_delta` before the completion gate runs. The gate governs the final delivered/persisted text and the card; it cannot un-show streamed text. An incremental stream gate is explicitly out of scope.

### 2.4 `ui/handlers/agent_runtime_handler.py` — the card

When a COMPLETED `TurnResult` carries `metadata["prose_violations"]`, post **one** `agent_action` feed card through the already-wired feed handler (`set_feed_handler`, `ui/window.py:739`):

- title: `Prose lint: <n> violation(s)` (hard violations first in the body)
- body: the violation details, capped, plus the char count
- **no** `file_path`, **no** accept/reject metadata — this card is informational and must not become actionable.

Verify `FeedCardData`'s exact field names and the `add_card` signature before writing this (Rule 3). If the card requires fields this path cannot supply, report rather than fabricate.

### 2.5 Files NOT changed

- `agent/enforcement.py` — tool tiers only; `check()` returns early for non-write tools (`:2455`). Do not extend it.
- `utils/spellcheck.py` — enchant subprocess; not used (determinism, no subprocess on the chat path).
- `models/conversation.py` — no message-schema change; violations ride `TurnResult.metadata`.
- `utils/env_security.py` — no new subprocess, no env surface.
- `prompts/system/*.md`, agent YAML — the gate is code, not prompt text (the PM's explicit requirement).
- `agent/tools.py` — no new tool; no approval-surface change.

---

## 3. Data flow

1. `_run_loop` reaches a text-delivering COMPLETED path with candidate text.
2. `_prose_gate` → `check_prose(text, load_prose_config())` → `ProseResult`.
3. `prose_gate_decision(result, self._prose_retries.get(sk, 0))`:
   - `"pass"` → `_terminate_turn` unchanged.
   - `"retry"` → `_pending_stuck_messages[sk].append(result.correction_text())`; `_prose_retries[sk] += 1`; `continue` → next `_call_llm_once` pops and injects the correction at `:3662` → new text → gate again → `"flag"` (budget spent).
   - `"flag"` → violations into `completed_meta` → `_terminate_turn` → ARH posts the card.

---

## 4. File change summary

| File | Change | Lines | Risk |
|---|---|---|---|
| `agent/prose_lint.py` | new — checker, lexicon, config, gate decision | ~300 | Low (pure) |
| `agent/runtime.py` | `_prose_retries` state, `_prose_gate`, 3 call sites | ~60 | **Medium** (turn-state) |
| `ui/handlers/agent_runtime_handler.py` | prose-violation card | ~35 | Low |
| `tests/test_spec69_prose_lint.py` | new — checker + decision | ~250 | Low |
| `tests/test_spec69_runtime_gate.py` | new — seam behaviour with a fake runtime | ~150 | Medium |

---

## 5. Implementation order

1. `agent/prose_lint.py` checker + `ProseConfig` + `load_prose_config` + tests (no runtime). Verify.
2. `prose_gate_decision` + its tests. Verify.
3. Runtime seam: state, `_prose_gate`, the three call sites, per-turn reset. Verify with a fake runtime per the existing `test_turn_prep_off_thread` / `test_agent_runtime` conventions (read them first).
4. ARH card. Verify the `FeedCardData` contract first.
5. Acceptance rows (§6) + mutations.

---

## 6. Acceptance criteria

| Row | Outcome |
|---|---|
| R-69-1 | `check_prose` flags `over_limit` at 1001 chars and not at 1000; raw length, including fenced code. |
| R-69-2 | `check_prose` flags `non_english` for CJK, Cyrillic, Arabic, Hebrew, Thai, Devanagari, Hangul, Katakana, Hiragana, Greek samples; does NOT flag Latin text with accents, emoji, or box-drawing characters. |
| R-69-3 | Masking: fenced code, inline code, URLs, and paths never produce `unapproved_word` / `forbidden_construct` / `sentence_length` violations. |
| R-69-4 | Lexicon: approved root + `-s/-es/-ed/-ing/-ly/-er/-est` accepted; identifier/path/acronym tokens always accepted; unknown plain words flagged soft; reports capped at `MAX_REPORTED_VIOLATIONS` with a count. |
| R-69-5 | `prose_gate_decision` ladder: hard+0 retries → `retry`; hard+1 → `flag`; no hard → `pass`; soft-only → `pass`. |
| R-69-6 | Runtime: a hard violation on the first attempt injects one correction and does NOT terminate the turn; the second attempt delivers and records `prose_violations`; the counter resets on the next turn. |
| R-69-7 | The hard-cap/judge close path (`:4149`) delivers with a flag and never retries. |
| R-69-8 | A checker exception inside `_prose_gate` logs and delivers the original text (the gate can never lose a turn). |
| R-69-9 | ARH posts exactly one non-actionable card when violations are present, and none when absent. |
| R-69-10 | `load_prose_config` returns defaults for missing/unreadable/malformed override; a project directory containing `prose.json` has no effect. |

---

## 7. Edge cases

| Case | Expected |
|---|---|
| Text exactly 1000 chars | `pass`. |
| Text 1001 chars, all English | `over_limit` hard → retry. |
| Empty or whitespace text | `pass` (the runtime's own empty-content handling owns this). |
| Emoji, box-drawing, arrows, accented Latin | Not `non_english`. |
| A fenced code block containing Chinese | Not `non_english` (masked). |
| Inline code `` `变量` `` | Not `non_english` (masked). |
| A 40-word sentence inside a fence | Not `sentence_length` (masked). |
| Correction text itself over 1000 chars | Impossible by construction — `correction_text()` must be short and is covered by a test. |
| Retry budget spent and still over limit | Deliver + flag. **No truncation** (ruling 2). |
| Checker raises | Log, deliver original text, no retry (R-69-8). |
| Turn ends via cancel mid-retry | Existing cancel path wins; no gate call after cancellation. |
| Two sessions interleaved | `_prose_retries` is session-keyed; no cross-talk. |

**Open question for the PM (does not block implementation — default stated):** does the 1,000-char limit count fenced code? Default: **yes, raw output length** (simplest reading of "the output"). `ProseConfig` exposes the knob if you later want code excluded.

---

## 8. ARCHITECTURE.md updates required

- §3.21 — new subsection: chat prose lint (policy owner, hard vs soft, retry ladder, streaming limitation, app-owned config).
- §3.21 — note that `enforcement.json` remains project-supplied and is NOT the prose policy source.
