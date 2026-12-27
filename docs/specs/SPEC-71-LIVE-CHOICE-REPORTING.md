# SPEC-71: GENERIC LIVE-SECTION INTERACTION REPORTING + IN-BUBBLE PLACEMENT (Draft v3 — second audit amended)

Status: Draft v3.1 — two audits + v3 pins folded (0C/0H/2M/4L; Debugger: clean enough to implement) — implementation-ready
Date: 2026-12-26 (v1/v2/v3)
Owner: Supervisor
Basis: PM request 2026-12-26 (radio click reaches agent; live section inside bubble), expanded same day (any JS interaction, not only multiple choice); audit report `.crabcakes/debugger_audit_spec71.md`

## 0. Summary

One uniform channel for **any** interaction inside an agent live section, plus in-bubble placement:

1. **Generic interaction reporting.** Any control in a live section — buttons, radios, checkboxes, selects, sliders, toggles, tabs, form fields, canvas clicks — reports through one bridge method, `report_interaction`, carrying a structured event `{control, value, action?, section}`. The surface validates the event against the section's **declared capability set** (§2.2), then delivers it as a normal user message to the bound session. This supersedes v1's radio-only `report_choice` design: one method, one validation path, for every control class.
2. **In-bubble placement.** Non-fullbleed live sections render inside the agent bubble chrome (option a per audit BUG #1: on the incremental injection path they get their own box; grouping with neighbours happens on full-document rebuild — R-71-4 amended accordingly).

Safety invariant (unchanged from the bridge's founding contract): page JS can only *report*; consequential actions (`exec_command`, `write_file`, `edit_file`, `approve_exec`) still go through the human approval card and stay pending until resolved. The interaction channel never executes anything and can only deliver **declared** values. Declared action names are delivered verbatim as user text — agent-authored strings with the same standing as agent prose; the approval boundary is unchanged (audit v2 BUG #15, owned here).

## 1. Non-goals

- No new consequential methods, no change to the approval path, cap/drop logic, or poll mechanics.
- No script-message handler / new WebKit surface: reporting rides `__dcBridgeQueue` (SPEC-19 deliberate).
- No free-text delivery beyond declared fields (§2.2 — text inputs are supported ONLY as declared fields with their own charset/length rules).
- No change to canvas append path beyond the `fullbleed=True` kwarg (audit BUG #11) and the report refusal for canvas keys (audit BUG #3).
- No drag-and-drop, no file upload from page JS.

## 2. Design

### 2.1 Bridge method: `report_interaction` (report class)

`utils/live_bridge.py` — third method class beside consequential and read-only, mirroring `set_reader` (`:74`) exactly, including its defensive return-shape validation (audit BUG #12):

- `REPORT_METHODS = frozenset({"report_interaction"})`.
- `LiveBridge.set_interaction_reporter(cb)`; `cb(params) -> dict`. Defensive shape (pinned by tests): non-dict return, or `accepted is not True` → `{status:"error", id, data:{reason: <reporter's non-empty str reason else "report refused">}}`; accepted → `{status:"ok", id, data:{}}`. Reporter exception → error result, never propagated. No reporter wired → error `"no reporter wired"` (G6).
- Never pending, never an approval card. `chat_surface.py:1378` drain branch: synchronous result for `READ_ONLY_METHODS or REPORT_METHODS` (audit BUG #9: error results take the same branch).
- Params contract (page → bridge), all JSON-serializable:
  ```
  {"section": <live section key str>, "control": <str>, "action": <str, optional>,
   "value": <str>, ...optional declared extra fields as str}
  ```
  The bridge validates nothing; the reporter (§2.2) validates everything.

### 2.2 Declared capabilities (the security line)

A live payload MAY declare what it may report. Declaration lives on the section element, parsed with HTMLParser (audit BUG #4 — no regex over quotes; the in-tree flattener pattern), at `append_live` — every append including replay (audit BUG #2):

```html
<section class="live-section"
  data-live-report='{
    "controls": {
      "color":      {"values": ["red", "blue"]},
      "agree":      {"values": ["yes", "no"]},
      "qty":        {"values": ["1","2","3"], "one_shot": false},
      "note":       {"text": {"max_chars": 200, "charset": "printable"}},
      "canvas-map": {"actions": ["click"], "point": true}
    }
  }'>
```

Rules:
- `controls` maps control name → spec, **≤ 50 controls** (audit v2 BUG #3.1). A spec has exactly one of:
  - `"values": [str, ...]` — enumerated values (radio/select/checkbox-with-enum). Caps: `values`/`actions` MUST be lists — non-list → whole declaration invalid (audit BUG #3.2: a string would otherwise iterate chars / substring-match). ≤ 50 values, each ≤ 200 chars, all `str` (non-str element → whole declaration invalid, logged).
  - `"text": {"max_chars": int, "charset": "printable"}` — free text (text inputs, sliders as text). `max_chars`: `type(v) is int and 0 < v <= 500`, else invalid declaration (audit v2 BUG #12 — bool/str/float refused). Charset predicate (audit v2 BUG #7): every char satisfies `ch.isprintable() or ch == " "` AND `unicodedata.category(ch)` does not start with `"C"` (rejects U+202E bidi override and other Cf/Cc; NBSP is Zs and `isprintable()` is False for it — `" "` allowance covers plain space only, so NBSP is refused: accepted, documented).
  - `"actions": [str, ...]` + optional `"point": true` — event-shaped controls (buttons, canvas). `point`/`one_shot` type pin (audit v2 BUG #4/#12): non-bool → invalid control spec. Point values: `type(v) is int` (bool excluded — audit v2 BUG #5) and 0..10000.
- **One-shot default (audit v2 BUG #4)**: exactly one key name, `one_shot`. Default by kind: `values` → true (spent on first accepted report); `text` → false (sliders stay live); `actions` → false unless declared `one_shot: true`. **Unknown keys in a control spec → invalid declaration, fail-closed (audit v3 BUG #2)** — key drift must be loud, never silently ignored.
- **Duplicate JSON keys (audit v3 BUG #3)**: parse with an `object_pairs_hook` rejecting duplicate keys at every level → invalid declaration (fail-closed), covering intra-declaration duplicates, not only cross-declaration union duplicates.
- **Declaration semantics (audit v2 BUG #3.3/3.4)**: duplicate `data-live-report` attribute on one element → declaration invalid (fail-closed). Multiple/nested section elements in one payload → **union** of all declarations into the append's registry entry, matched by control name (later duplicate control name → invalid, fail-closed).
- **Fail-whole (audit v2 BUG #13)**: any parse/validation failure (bad JSON, caps, types) → section declares NO controls, logged once. No partial credit.
- **Emission contract (audit v2 BUG #3.5)** — agents MUST emit the declaration entity-escaped (`html.escape(json.dumps(...), quote=True)`): apostrophes as `&#39;`, quotes as `&quot;`. An unescaped `'` inside a single-quoted attribute truncates the JSON → whole declaration refused (loud enough in testing; the contract is stated in §4 step 5 docs). HTMLParser with `convert_charrefs=True` decodes entities before `json.loads`.
- Reporter validation of an incoming event — **pinned order (audit v2 BUG #8)**:
  0. Size: `len(json.dumps(params)) <= 2000` (re-serialized size; boundary tests use the re-serialized measure — non-ASCII inflates ~6× under `ensure_ascii`, audit v3 BUG #6, intentional).
  1. Strip `value`/text fields first (`str.strip()`); ALL subsequent checks and the delivered text use the stripped value.
  2. `section` names a currently-live section (§2.3) whose declaration contains `control`.
  3. Shape matches the control's spec (value ∈ enum / text charset+length / action ∈ list + point rule with `type(v) is int`).
  4. Stripped value must not start with `/` or `@` (audit BUG #7 — delivery goes through the full send pipeline; refuse command/mention-shaped deliveries at the reporter, cheap and honest).
- Any failure → not-accepted with a reason; send callback never called.
- **No declaration → no reporting.** A section without `data-live-report` refuses every event. Fail-closed by construction.
- **Delivered-text format (audit v2 BUG #5)** — the reporter builds the user message as: enum → the value; text → the text; actions → the action name; actions+point → `<control>:<action> (<x>,<y>)`. This format is contract (agents parse it back).

### 2.3 Section identity + session binding (audit BUG #3, v2 BUG #1/#2/#11)

**Routing decision (audit v2 BUG #1 — pinned, no improvisation):** delivery goes through the **same pipeline as a typed send in that surface** — i.e. the surface's ordinary send path (command/mention interpretation included, hence the reporter-side `/`/`@` refusal, rule 4 above). The stamped session is used for **targeting/validation**, not as a solo-send bypass:

- **Stamp at append**: `append_live(..., session_key=None)` (keyword-only, default None → refuse — audit v2 H7: a missing thread is safe refusal, never misdelivery). ALL THREE production callers thread it (audit v2 BUG #2): `_append_composed` (`chat_render_handler.py:146`), canvas (`window.py:1411` — passes None, refuses), and `ChatSurface.end_stream` (`chat_surface.py:1840` — threads its `session_key` param). Registry entry stores it.
- **Sender factory (pinned mechanism b, audit v3 BUG #1)**: the factory is minted **per-surface inside `_surface_for`** capturing the cache `display_key` (mirroring the `live_bridge_approver` precedent exactly — a per-surface closure, not a lookup). The reporter passes the stamped `session_key` for **validation only**; `sender = factory(display_key)` performs the surface's ordinary typed-send pipeline for that display key (project box → full `on_send` semantics incl. room routing; agent box → that agent). **No session→display lookup exists on the surface** — `ChatSurface` carries no display-key identity; the closure captures it. Canvas keys (`canvas:`/`welcome:` — mirror `chat_handler.py:231` early-return) refuse. The surface attr under (b) is a resolved `_choice_sender`, not a factory (audit v3 BUG #4). **No echo bubble: delivery is silent** (Supervisor ruling, post-audit #5) — the delivered text renders no "You" bubble on any branch; the live section itself is the affordance, and routing (room resolver, reply-target rule) matches `on_send` exactly.
- R-71-1 reworded to this (§2.9).

**Trust boundary (audit v2 BUG #11/H1)**: bridges are per-surface/per-document. Any script in the document can name any live section id on that surface — the guarantee is **declared-capabilities + stamped session within that surface**, not per-section isolation. Cross-surface reporting is impossible (separate bridges/queues). The page reads its own `data-live-id`; a mismatched id is convention, not a boundary.

### 2.4 One-shot + spent state (audit BUG #5, v2 BUG #6)

- Controls with `one_shot` true (default by kind, §2.2) are spent on first accepted report.
- Spent state lives in the **row dict** (`"spent_controls": [names]`, frozen at accept time like `color`/`ts` in `append_message`), and pool-derivation skips spent controls — surviving in-process rebuild/compaction.
- **Accepted limitation (audit v2 BUG #6)**: fresh replay after app restart re-derives controls from payload text with an empty spent set — spent state does not persist across restarts. Same class as the canvas note; R-71-3 amended to claim only in-process survival.
- Multi-shot controls (text/sliders, non-one-shot actions) stay live until flatten.
- Per-section pool (§2.3 boundary): spent applies to the reporting section's control.

### 2.5 In-bubble placement (audit BUG #1 — option a)

- `_blocks_html`: a live row WITHOUT fullbleed renders inside the agent box (chrome, stamp; copy button per §2.6 note). **On the incremental injection path it forms its own box** (delta-only rendering — grouping with previous rows happens only on full rebuild/compaction). R-71-4 amended: "in-bubble; grouped on rebuild, own box on inject" — honest v1, tested via `_inject_new_rows` deltas, not only `_blocks_html`.
- Fullbleed sources (either may set it, kwarg wins — audit BUG #11): (a) `append_live(..., fullbleed=True)` kwarg — canvas passes this; (b) payload attribute `data-fullbleed="1"` parsed by HTMLParser at append (no substring scan). Row dict stamps `"fullbleed": bool`.
- Grouping on rebuild: live rows join the same-agent run like any row.
- **Placement keys on a row flag, not `live_id` presence (audit v2 BUG #9, v3 item 9)**: **the row flag is the mechanism** — `_blocks_html` receives rows only and cannot see the registry. `append_live` stamps `"live_placed": True` on the row; `_flatten_live_section` clears it when rewriting `row["html"]`. A flattened row (live_id retained, flag cleared) renders as a STATIC row (groups normally; its retained attrs are inert). Placement branches on the flag, never bare `live_id`.
- Persisted lineage (audit BUG #2, corrected): surface rows are an in-memory deque; history re-renders from message TEXT. Flags (`fullbleed`, declarations) are re-derived from payload text at every `append_live` — nothing extra persists.
- **Canvas (audit v2 BUG #10 — verified negative)**: canvas HTML is never persisted (tool-result line only; no canvas store, no replay path exists). New-append fullbleed via the kwarg covers all canvas rendering. No implementer-verification item remains.

### 2.6 Copy-button note (audit BUG #6, corrected)

In-bubble live rows get the copy button (live tier on, role != user). Copy copies the first `.msg-body`'s textContent — for a live island that is the JSON payload source (garbage). V1 decision: **exclude live rows from copy-button emission** (a box whose first row is live shows no copy button; a grouped box with prose first keeps it and copies prose only). Documented; test pinned.

### 2.7 Wiring

- `ChatSurface.__init__`: `choice_send_fn=None` param (factory, §2.3); `set_interaction_reporter(self._report_interaction)` after bridge construction (`:935`).
- `create_chat_surface` (`chat_surface.py:1989`): thread the factory like `live_bridge_approver` (`set_live_bridge_approver` pattern).
- `chat_surface.py:1378`: drain branch extended to `REPORT_METHODS`.
- `append_live` signature: `append_live(payload_html, agent_name=None, agent_color=None, *, session_key=None, fullbleed=False)` — session_key keyword-only, default None → refuse (audit v2 H7). ALL THREE callers: `_append_composed` (threads session), `end_stream` (threads its session_key param), canvas (passes `fullbleed=True`, no session_key → refuses reports).

### 2.8 Testing strategy (audit BUG #8 — split plain/xvfb; named mutants)

Plain (no GTK):
- Bridge: report ok/error shapes incl. malformed reporter returns (None, non-dict, `accepted="yes"`, no-reason) — pinned per BUG #12; exception containment; no-reporter error; consequential/read-only regressions unchanged.
- `_blocks_html`: non-fullbleed live in box; fullbleed top-level; grouping on rebuild; copy-button exclusion for live-first boxes; **flattened row (live_id retained, registry gone) renders as static grouped row**.
- Declaration parsing (HTMLParser): valid enum/text/actions; apostrophe values via entity emission (`Don&#39;t` ✓ / raw `'` → invalid, logged); non-list `values`/`actions` → invalid; duplicate attr → invalid; control count > 50 → invalid; non-str elements → invalid; `max_chars` bool/str/0 → invalid; non-bool `one_shot`/`point` → invalid; multi-section union + duplicate-name → invalid; absent declaration → no controls.
- Reporter via `ChatSurface.__new__` fake — init list spelled out (reporter-only scope, audit v2 BUG #14; attr shape per v3 BUG #4 mechanism (b)): `_live_bridge`, `_live_sections`, `_rows`, `_destroyed=False`, `_choice_sender` (resolved closure, not a factory). Real-`ChatSurface` xvfb tests cover the drain path.
- Point validation: `{"x": true}` refused (bool-as-int); `1.5` refused; delivered format `"<control>:<action> (<x>,<y>)"` asserted.
- Charset: U+202E refused; NBSP refused; emoji allowed.
- **Streaming path (audit v2 BUG #2, v3 BUG #5)**: the LOAD-BEARING production path is `ChatRenderHandler.end_streaming` → `_append_to_surface` → `_append_composed` (`chat_render_handler.py:973`) — test drives THAT path with a live fence and asserts the stamped registry entry + accepted report. The surface's own `end_stream` threading is defence-in-depth (M6 covers it).

xvfb (real `ChatSurface()` per house pattern):
- Injection-path placement: delta append of a non-fullbleed live row after a prose row → own box, in-bubble (R-71-4 amended); full rebuild → grouped.
- End-to-end: real surface + real bridge + fake send fn; dispatch `{section, control, value}` through `_drain_bridge_queue`; send fn receives the delivered text.

Mutants (must die; test shapes pinned per audit v2 BUG #16):
- M1: reporter accepts any control (skip declaration check) — killed by undeclared-control refusal test.
- M2: enum check skipped (any value accepted) — killed by out-of-enum refusal.
- M3: spent-state not frozen into row — killed by spend → **registry-loss simulation** (fresh surface / re-derivation from row) → still spent. (A mere `_blocks_html` re-render does NOT kill M3.)
- M4: fullbleed kwarg ignored — killed by a **canvas-path** test (the `window.py:1411` caller), not only a surface test.
- M5: `/`/`@`-prefix check removed — killed by command-shaped refusal test.
- M6: `end_stream` session threading removed — killed by the streaming-path stamped-entry test.

### 2.9 Acceptance criteria

- R-71-1: A compliant interaction event (declared control, valid value) from a live section is delivered through that surface's ordinary typed-send pipeline (project box → full room routing; agent box → that agent), targeted by the section's stamped session. Canvas/absent-session sections refuse.
- R-71-2: Undeclared control, out-of-enum value, over-length/control-char text, `/`- or `@`-prefixed value, unknown section, oversized event → all refused; no message sent.
- R-71-3 (amended): One-shot controls spend on first accepted report and stay spent across in-process rebuild/compaction (row-frozen). Fresh replay after restart re-derives controls — spent state does not persist across restarts (accepted limitation).
- R-71-4 (amended): Non-fullbleed live sections render inside the agent bubble; on incremental injection they form their own box, grouping with neighbours only on full rebuild. Flattened rows render as static grouped rows.
- R-71-5: `data-fullbleed="1"` OR `append_live(fullbleed=True)` renders top-level verbatim as today.
- R-71-6: Consequential + read-only bridge behaviour byte-identical; reports resolve synchronously, never pending.
- R-71-7: A live-first agent box shows no copy button; a prose-first grouped box copies prose only.

## 3. Risks / open questions

- Spent state does not survive app restart (accepted limitation, §2.4/R-71-3).
- The agent authoring contract (declare `data-live-report` entity-escaped, emit `report_interaction` calls, `data-fullbleed` for edge-to-edge) needs a docs/prompt touch — §4 step 5; until then agents won't use it reliably. Acceptable v1 sequencing.
- HTMLParser extraction runs per append (including replay of long histories) — declaration parse is O(payload); payloads are already capped by `_cap_row_html`. Fine.
- Invalid declarations fail whole and are logged once (audit v2 BUG #13) — a malformed agent declaration silently disables reporting for that section until the agent fixes its emission.

## 4. Implementation order

1. `utils/live_bridge.py`: `REPORT_METHODS`, `set_interaction_reporter`, `_finish_report` (defensive shape), dispatch branch.
2. `ui/views/chat_surface.py`: declaration parser (HTMLParser), registry fields (`choices`, `session_key`, `fullbleed`, row `spent_controls`), `_report_interaction` validator, `append_live` kwargs, `_blocks_html` placement + copy exclusion, drain-branch extension.
3. `chat_surface.py:1989 create_chat_surface` factory threading; `_append_composed` + `end_stream` session_key threading; canvas kwarg.
4. Tests per §2.8 incl. mutants M1–M6.
5. Docs: ARCHITECTURE.md §3.21z entry (third method class, declaration + entity-escaping emission contract, placement rule, copy exclusion) + live-fence authoring guidance.
