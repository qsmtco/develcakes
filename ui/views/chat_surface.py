# ui/views/chat_surface.py — WebKit-hosted chat transcript (SPEC-06 R2A).
#
# DEVIATION (JS-off-won, ruling R2 — supersedes the spec's JS-bridge sketch):
# the spec §2/§6 sketch assumed a JS bridge (run_javascript appends). JS is
# OFF for content (security ruling), so there is no bridge and no
# run_javascript. The WINDOWED DOM therefore lives on the PYTHON side:
# ChatSurface keeps a bounded deque (default 500) of rendered message rows
# and re-renders the whole document via WebView.load_html on append. Re-
# renders are COALESCED (idle_add + dirty flag — at most one pending render,
# ~10/s under streaming). Live nodes are bounded by construction: the deque
# IS the window. Spec §6's 10k-append test is satisfied without JS.
# Known cost (accepted): full-document reload resets scroll; SP-later may
# add scroll restore if the PM asks.
#
# SMART SCROLL (2026-10-07, SPEC-17 SP1): the DOCUMENT scrolls, not a GTK
# adjustment. Before each full-document load the surface READS the document
# position (`_read_scroll_script` → `_pending_scroll`); when the load
# FINISHES it APPLIES the captured intent (bottom, or the reader's y). The
# WebView is a DIRECT child of ChatSurface — there is no ScrolledWindow
# around it (SPEC-58 §2a).
#
# WebKit 6.0 only (spec §2 edge table); if the introspection namespace does
# not load, chat fails at boot by design (SPEC-58 §2b PM decision Option A —
# the text-view escape hatch was retired).
# Call sites import ChatSurface — it is the WebKit class when WebKit is
# present.
#
# CSS: token/color styling lives in _BASE_CSS classes (tok-*/lang-*/terminal/
# task-*/message-row) — no inline styles (SP2 contract). The classes
# survive because the sanitizer's class policy (render/sanitize.py, SP3
# ruling) allowlists exactly this vocabulary.

import html
import json
import logging
import re
import unicodedata
from collections import deque
from datetime import UTC, datetime
from html.parser import HTMLParser

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

# SPEC-19 SP2 §2.1: the whole-message ```live fence detector (pure — no
# rendering, no sanitizer changes). Imported here because the SURFACE owns the
# live tier decision (see `append_message`).
from render.html import live_fence

logger = logging.getLogger(__name__)

from utils.config import get_env
from utils.live_bridge import READ_ONLY_METHODS, REPORT_METHODS, LiveBridge
from utils.live_guard import LiveGuard
from utils.live_reader import read_local_image

try:
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit

    _WEBKIT_VERSION = "6.0"
except (ValueError, ImportError):  # pragma: no cover - environment-dependent
    # No 4.1 fallback branch: the 4.x family's introspection namespace is
    # "WebKit2", NOT "WebKit". When WebKit is unavailable the app fails at
    # boot by design (SPEC-58 §2b Option A — the text-view escape hatch
    # was retired; `create_chat_surface` raises).
    WebKit = None
    _WEBKIT_VERSION = None

# SPEC-57 §2a: WebKit's default clear color is opaque white. Paint the
# canvas #1a1b26 before the first load_html; do not call again after a load.
_CANVAS = "#1a1b26"


def _apply_canvas_color(webview) -> None:
    """Draw #1a1b26 before the page paints.

    WebKit's default is opaque white. The call has to happen before the
    first load_html. set_background_color returns None. A later call does
    not refresh the accelerated-compositing clear color, so do not call
    this again after a load.
    """
    rgba = Gdk.RGBA()
    if not rgba.parse(_CANVAS):
        logger.error("canvas color %s did not parse", _CANVAS)
        return
    try:
        webview.set_background_color(rgba)
    except Exception:
        logger.exception("set_background_color failed")

# DEVELCAKES_LIVE_JS kill-switch (SPEC-19 SP2 — DEFAULT ON; =0 disables).
# When ON: the transcript view runs with JS enabled + the LiveGuard enforcement
# boundary attached, and appends become INCREMENTAL DOM injection via
# evaluate_javascript (the F1 decision) instead of a full-document load_html;
# a ```live fence appends a LIVE SECTION (T3).
# When OFF (=0): the pre-SP2 posture (JS off, full-document rebuild) and a
# ```live fence degrades to T2 static via sanitize_agent_html.
_LIVE_JS_FLAG = "LIVE_JS"


def _live_js_enabled() -> bool:
    """SPEC-19 §4 kill-switch — SP2 default flips ON.

    Live JS is ENABLED by default (`DEVELCAKES_LIVE_JS=1` is now redundant);
    `DEVELCAKES_LIVE_JS=0` disables it. Disabled → the chat surface keeps the
    SPEC-06 ruling (JS off, full-document rebuild) and a ```live fence degrades
    to T2 static (sanitize_agent_html — see chat_render_handler).

    "Set" is presence, not truthiness (utils.config.get_env D2): ONLY the
    exact string "0" disables; anything else (unset, "", "1", "true") is ON.
    Preserving the old-name fallback lets `CRABCAKES_LIVE_JS=0` still kill it.
    """
    try:
        return get_env(_LIVE_JS_FLAG) != "0"
    except Exception:  # noqa: BLE001 — flag read must never break surface construction
        return True


# SPEC-19 §3 E3 (SP1 stub): the injection IIFE. `json.dumps(html)` guarantees
# the payload is a SAFE JS string literal — markup is NEVER interpolated raw.
#
# FOLLOW TRANSACTION (SPEC-17 × SPEC-19 re-derivation, 2026-10-08): injection
# is ONE atomic scroll transaction in a single JS execution — measure
# at-bottom BEFORE the append, pin AFTER it (no async read/apply gap → no
# queued-append race). If the reader was at the bottom, a bounded rAF "settle
# tail" keeps the bottom pinned through post-append height growth
# (live-section animations — F10); it aborts the moment the reader scrolls
# away (never fights the reader) and is doubly bounded: exits after
# `_FOLLOW_SETTLE_FRAMES` frames with no height change, hard cap
# `_FOLLOW_TAIL_CAP` frames. The threshold is `_BOTTOM_THRESHOLD`
# interpolated as a NUMBER (`:g` → "80") — never a second literal.
# The SAME tail runs on the load-path bottom apply (`_bottom_and_settle_script`)
# — resurrection re-runs live-section timers and regrows heights AFTER the
# FINISHED apply (probe R7: a bottom reader drifted 960px without it).
_FOLLOW_SETTLE_FRAMES = 30  # ~0.5 s at 60 fps with no change → settled
_FOLLOW_TAIL_CAP = 420      # ~7 s — the tail must never run away


def _settle_tail_js() -> str:
    """The bounded rAF settle tail (shared by the injection transaction and
    the load-path bottom apply). Assumes `el` and `atBottom()` are in scope.
    Re-pins on every height change while the reader stays at the bottom;
    aborts the moment the reader scrolls away (never fights the reader);
    exits after `_FOLLOW_SETTLE_FRAMES` stable frames or the hard cap."""
    return (
        "  var lastH = el.scrollHeight;"
        "  var frames = 0;"
        "  var stable = 0;"
        "  (function tail() {"
        "    frames += 1;"
        f"    if (frames > {_FOLLOW_TAIL_CAP}) {{ return; }}"
        "    if (!atBottom()) { return; }"
        "    var h = el.scrollHeight;"
        "    if (h !== lastH) { lastH = h; stable = 0; el.scrollTop = h; }"
        f"    else {{ stable += 1; if (stable > {_FOLLOW_SETTLE_FRAMES}) {{ return; }} }}"
        "    window.requestAnimationFrame(tail);"
        "  })();"
    )


def _bottom_and_settle_script(threshold: float) -> str:
    """Bottom pin + settle tail — for applies onto a document whose LIVE
    sections will re-animate height AFTER this executes (resurrection re-runs
    their timers; probe R7: the reader at bottom drifted 960px without it)."""
    return (
        "(function () {"
        f"  var T = {threshold:g};"
        "  var el = document.scrollingElement || document.documentElement;"
        "  function max() { return Math.max(0, el.scrollHeight - el.clientHeight); }"
        "  function atBottom() { return (max() - (el.scrollTop || 0)) <= T; }"
        "  el.scrollTop = el.scrollHeight;"
        + _settle_tail_js()
        + "})();"
    )


def _inject_script(row_html: str, threshold: float) -> str:
    """Build the append-injection script for one row's HTML (json.dumps-safed).

    Atomic follow transaction (see the block comment above). Returns
    'followed' (reader was at bottom — pinned + settle tail armed) or 'held'
    (reader was up — position preserved, nothing pinned); probes read the
    value, the eval callback ignores it.
    """
    return (
        "(function () {"
        f"  var T = {threshold:g};"
        "  var el = document.scrollingElement || document.documentElement;"
        "  var host = document.getElementById('transcript');"
        "  if (!host) { host = document.documentElement; }"
        "  function max() { return Math.max(0, el.scrollHeight - el.clientHeight); }"
        "  function atBottom() { return (max() - (el.scrollTop || 0)) <= T; }"
        "  var wasBottom = atBottom();"
        "  var tpl = document.createElement('template');"
        f"  tpl.innerHTML = {json.dumps(row_html)};"
        "  host.appendChild(tpl.content);"
        "  if (!wasBottom) { return 'held'; }"
        "  el.scrollTop = el.scrollHeight;"
        + _settle_tail_js()
        + "  return 'followed';"
        "})();"
    )


# ── SPEC-19 SP2: the live-section machinery ──────────────────────────────
#
# A live section is `<section class="live-section" data-live-id="N">`. The
# agent payload is carried in an INERT JSON data island
# (`<script type="application/json" class="dc-live-src">JSON</script>`):
# markup embedded this way never executes — not via `template.innerHTML`
# (probe: SP2 probe row 2/4) and not via load_html (a JSON script is not a
# JS script; probe row A). Resurrection is an EXPLICIT, scoped pass that
# parses the island and re-creates only the inline scripts (E3).
#
# Why not embed the raw markup directly? Because the FULL-document rebuild
# path uses `load_html`, which DOES execute inline `<script>` in the document
# (probe row 1). The island keeps the rebuild inert so resurrection is the
# single execution point in every path.
#
# PROBE-PINNED (SP2, WebKit 2.52.6 / xvfb) — .debug/spec19_sp2_probe*.py:
#   * template.innerHTML <script> is inert; a RE-CREATED node executes.
#   * a JSON-MIME script never executes (island is safe in load_html).
#   * setTimeout/setInterval/rAF can be wrapped and the ORIGINAL clear
#     functions stop exactly the attributed handles (A stopped, B kept).
#   * stripping on* attributes makes a synthetic .click() a no-op.

_LIVE_SECTION_CAP = 10

# SPEC-19 SP2: an incremental live surface may accumulate orphaned DOM rows
# beyond the deque window (the deque evicts; the DOM keeps append-only). Once
# the DOM exceeds the deque by this slack, force the compaction rebuild so the
# DOM re-converges on the window (and evicted live sections flatten). Keeps the
# DOM bounded (P11 invariant) without a reload per append.
_DOM_COMPACT_SLACK = 100

# Timer shims (F9) — installed ONCE per WebView (window-guarded). Handles are
# attributed to the section whose scripts are currently executing: the
# resurrection wrapper sets `window.__dcCurrentLive = id` immediately before
# appending that section's scripts and clears it after. Shims read it.
_LIVE_SHIM_JS = (
    "if (!window.__dcTimersInstalled) {"
    "  window.__dcTimersInstalled = true;"
    "  window.__dcTimers = {handles: {}};"
    "  window.__dcCurrentLive = null;"
    "  var _st = window.setTimeout.bind(window);"
    "  var _si = window.setInterval.bind(window);"
    "  var _raf = window.requestAnimationFrame.bind(window);"
    "  window.__dcOrig = {"
    "    clearTimeout: window.clearTimeout.bind(window),"
    "    clearInterval: window.clearInterval.bind(window),"
    "    cancelAnimationFrame: window.cancelAnimationFrame.bind(window)"
    "  };"
    "  window.__dcRecord = function (id, kind) {"
    "    var live = window.__dcCurrentLive;"
    "    if (live === null) { return; }"
    "    var h = window.__dcTimers.handles;"
    "    var b = h[live] || (h[live] = {timeout: [], interval: [], raf: []});"
    "    b[kind].push(id);"
    "  };"
    "  window.setTimeout = function (fn, ms) {"
    "    var extra = [].slice.call(arguments, 2);"
    "    var id = _st(function () { fn.apply(null, extra); }, ms);"
    "    window.__dcRecord(id, 'timeout');"
    "    return id;"
    "  };"
    "  window.setInterval = function (fn, ms) {"
    "    var extra = [].slice.call(arguments, 2);"
    "    var id = _si(function () { fn.apply(null, extra); }, ms);"
    "    window.__dcRecord(id, 'interval');"
    "    return id;"
    "  };"
    "  window.requestAnimationFrame = function (fn) {"
    "    var id = _raf(function (ts) { fn(ts); });"
    "    window.__dcRecord(id, 'raf');"
    "    return id;"
    "  };"
    "}"
)

# SPEC-27: section-scoped getElementById. Live sections share ONE transcript
# document, so a section script calling document.getElementById('chart')
# resolves the FIRST matching node in the whole transcript — typically an
# earlier message's section. The later card renders empty while the earlier one
# silently becomes controlled by the later script. No error, no warning.
#
# This shim scopes the lookup to the section that owns the executing script, so
# an author-chosen id resolves to the author's own node. Markup and scripts are
# NOT rewritten (SPEC-27 rejects source-rewriting as a correctness hazard).
_LIVE_ID_SHIM_JS = (
    "if (!window.__dcIdShimInstalled) {"
    "  window.__dcIdShimInstalled = true;"
    # Bound ONCE, by reference: the shim must call the captured original, never
    # document.getElementById by name, or it would recurse into itself.
    "  var _dcOrigGetById = document.getElementById.bind(document);"
    "  window.__dcOrigGetById = _dcOrigGetById;"
    "  document.getElementById = function (id) {"
    # Authority for scoping: the DOM parent of the RUNNING script. The
    # resurrect loop re-creates each section's <script> and appends it to the
    # section element, so execution is synchronous and currentScript is live
    # for the whole call. Never __dcCurrentLive — that is a data-live-id
    # value, not a selector-safe string, and must stay diagnostics-only.
    "    var root = null;"
    "    try {"
    "      if (document.currentScript"
    "          && document.currentScript.parentElement) {"
    "        root = document.currentScript.parentElement;"
    "      }"
    "    } catch (e0) { root = null; }"
    "    if (root) {"
    "      var esc = null;"
    "      try { esc = (window.CSS && CSS.escape) ? CSS.escape(id) : id; }"
    "      catch (e) { esc = id; }"
    "      var hit = null;"
    "      try { hit = root.querySelector('#' + esc); } catch (e2) { hit = null; }"
    "      if (hit) { return hit; }"
    # Non-CSS-valid ids (leading digits, dots, colons) need the attribute form.
    "      var attr = null;"
    "      try {"
    '        attr = id.replace(/\\\\/g, "\\\\\\\\");'
    "        hit = root.querySelector('[id=\"' + attr + '\"]');"
    "      } catch (e3) { hit = null; }"
    "      if (hit) { return hit; }"
    "    }"
    # Fall through to the document-global original: preserves the singleton
    # transcript lookup and any deliberate cross-section reference.
    "    return _dcOrigGetById(id);"
    "  };"
    "}"
)

# SPEC-19 SP4: the page-side bridge API, installed ONCE per document (window-
# guarded, same init slot as the timer shims). `call(method, params)` returns a
# Promise that resolves ONLY when the native side resolves the call after human
# approval (F6: no timeout — approvals take minutes). Native picks calls up by
# polling __dcBridgeQueue (see _LIVE_BRIDGE_POLL_MS + the surface's poll);
# resolution arrives as a `develcakes:result` CustomEvent.
_LIVE_BRIDGE_INIT_JS = (
    "if (!window.develcakes) {"
    "  window.develcakes = {"
    "    _pending: {},"
    "    _seq: 0,"
    "    call: function (method, params) {"
    "      window.develcakes._seq++;"
    "      var id = 'dc' + window.develcakes._seq;"
    "      var p = new Promise(function (resolve) {"
    "        window.develcakes._pending[id] = resolve;"
    "      });"
    "      window.__dcBridgeQueue = window.__dcBridgeQueue || [];"
    "      window.__dcBridgeQueue.push({method: method, params: params || {}, id: id});"
    "      return p;"
    "    }"
    "  };"
    "}"
)

# Native-side resolution: resolve the page Promise for `ID` with `STATUS`.
# __DC_RESOLVE__ is replaced with a json.dumps payload (id/status/data) — never
# interpolated raw (json.dumps makes it a safe JS literal).
_LIVE_BRIDGE_RESOLVE_JS = (
    "(function () {"
    "  var msg = __DC_RESOLVE__;"
    "  var resolve = window.develcakes && window.develcakes._pending[msg.id];"
    "  if (!resolve) { return; }"
    "  delete window.develcakes._pending[msg.id];"
    "  try { resolve(msg); } catch (e) {}"
    "  document.dispatchEvent(new CustomEvent('develcakes:result',"
    "    {detail: msg}));"
    "})();"
)
# with `src` (removed — never appended); preserves `type`; IIFE-wraps the body
# so a section's top-level declarations cannot collide with another's.
_LIVE_RESURRECT_JS = (
    "(function () {"
    "  __SHIMS__"
    "  var ids = __IDS__;"
    "  for (var a = 0; a < ids.length; a++) {"
    "    var id = ids[a];"
    "    var secs = document.querySelectorAll("
    "      'section.live-section[data-live-id=\"' + id + '\"]');"
    "    for (var b = 0; b < secs.length; b++) {"
    "      var sec = secs[b];"
    "      var island = sec.querySelector('script.dc-live-src');"
    "      if (!island) { continue; }"
    "      var payload;"
    "      try { payload = JSON.parse(island.textContent); }"
    "      catch (e) { payload = ''; }"
    "      var tpl = document.createElement('template');"
    "      tpl.innerHTML = payload;"
    "      var scripts = [];"
    "      var found = tpl.content.querySelectorAll('script');"
    "      for (var c = 0; c < found.length; c++) {"
    "        var nd = found[c];"
    "        var entry = {type: nd.getAttribute('type'),"
    "                     text: nd.textContent || ''};"
    "        if (nd.parentNode) { nd.parentNode.removeChild(nd); }"
    "        if (!nd.getAttribute('src')) { scripts.push(entry); }"
    "      }"
    "      var nodes = [].slice.call(tpl.content.childNodes);"
    "      for (var c = 0; c < nodes.length; c++) {"
    "        sec.appendChild(nodes[c]);"
    "      }"
    "      if (island.parentNode) { island.parentNode.removeChild(island); }"
    "      window.__dcCurrentLive = id;"
    "      for (var d = 0; d < scripts.length; d++) {"
    "        var s = document.createElement('script');"
    "        var t = scripts[d].type;"
    "        if (t) { s.setAttribute('type', t); }"
    "        s.text = '(function(){\\n' + scripts[d].text + '\\n})();';"
    "        sec.appendChild(s);"
    "      }"
    "      window.__dcCurrentLive = null;"
    "    }"
    "  }"
    "})();"
)

# F8/F9 flatten: remove scripts, strip on* attributes, clear EXACTLY this
# section's timers via the ORIGINAL clear functions.
_LIVE_FLATTEN_JS = (
    "(function () {"
    "  var ids = __IDS__;"
    "  var t = window.__dcTimers;"
    "  var orig = window.__dcOrig;"
    "  for (var a = 0; a < ids.length; a++) {"
    "    var id = ids[a];"
    "    var secs = document.querySelectorAll("
    "      'section.live-section[data-live-id=\"' + id + '\"]');"
    "    for (var b = 0; b < secs.length; b++) {"
    "      var sec = secs[b];"
    "      var sc = sec.querySelectorAll('script');"
    "      for (var c = 0; c < sc.length; c++) {"
    "        sc[c].parentNode.removeChild(sc[c]);"
    "      }"
    "      var all = sec.querySelectorAll('*');"
    "      for (var d = 0; d < all.length; d++) {"
    "        var at = all[d].attributes;"
    "        for (var e = at.length - 1; e >= 0; e--) {"
    "          if (/^on/i.test(at[e].name)) { all[d].removeAttribute(at[e].name); }"
    "        }"
    "      }"
    "    }"
    "    if (t && t.handles[id]) {"
    "      var h = t.handles[id];"
    "      for (var f = 0; f < h.timeout.length; f++) { orig.clearTimeout(h.timeout[f]); }"
    "      for (var g = 0; g < h.interval.length; g++) { orig.clearInterval(h.interval[g]); }"
    "      for (var i = 0; i < h.raf.length; i++) { orig.cancelAnimationFrame(h.raf[i]); }"
    "      delete t.handles[id];"
    "    }"
    "  }"
    "})();"
)


def _live_ids_js(ids) -> str:
    """JSON array of int ids — safe to interpolate (ints only)."""
    return json.dumps([int(i) for i in ids])


def _live_resurrect_js(ids) -> str:
    return _LIVE_RESURRECT_JS.replace(
        "__SHIMS__", _LIVE_SHIM_JS + _LIVE_ID_SHIM_JS + _LIVE_BRIDGE_INIT_JS
    ).replace(
        "__IDS__", _live_ids_js(ids)
    )


def _live_flatten_js(ids) -> str:
    return _LIVE_FLATTEN_JS.replace("__IDS__", _live_ids_js(ids))


# SPEC-56 §3c: the chat copy bridge's document script. Installed ONCE per
# document (window-guarded) from the live init slot at load-FINISHED — an
# IIFE, no globals, one delegated click listener for `.chat-copy-btn`.
#
# BRIDGE-GATED (the feed-audit lesson): the `.copied` class swap happens ONLY
# when `window.webkit.messageHandlers.chat` exists — a copy that didn't ship
# never asserts success. The text posted is the owning group's own body text
# (user-visible content). The only timer is the 1.2s ✓ (cleared on re-click).
_CHAT_COPY_JS = (
    "(function () {"
    "  if (window.__dcChatCopyInstalled) { return; }"
    "  window.__dcChatCopyInstalled = true;"
    "  function copyToChatBridge(btn) {"
    "    var bridge = window.webkit && window.webkit.messageHandlers"
    "      && window.webkit.messageHandlers.chat;"
    "    if (!bridge || !btn) { return; }"
    "    var box = btn.closest('.agent-box');"
    "    if (!box) { return; }"
    "    var body = box.querySelector('.msg-body');"
    "    var text = body ? (body.textContent || '') : '';"
    "    bridge.postMessage({action: 'copy', text: text});"
    "    btn.classList.add('copied');"
    "    clearTimeout(btn._chatCopyTimer);"
    "    btn._chatCopyTimer = setTimeout(function () {"
    "      btn.classList.remove('copied');"
    "    }, 1200);"
    "  }"
    "  document.addEventListener('click', function (ev) {"
    "    var node = ev.target;"
    "    if (!node || !node.closest) { return; }"
    "    var btn = node.closest('button.chat-copy-btn');"
    "    if (btn) { copyToChatBridge(btn); }"
    "  });"
    "})();"
)


def _live_section_island_html(live_id: int, payload_html: str) -> str:
    """The section markup used by the rebuild/inject path: the payload in an
    inert JSON data island (never executes; resurrected explicitly).

    `<` is escaped to `\\u003c` (JSON string escape) so the island's text can
    never be closed early by a `</script>` inside the payload.
    """
    enc = json.dumps(payload_html).replace("<", "\\u003c")
    return (
        f'<section class="live-section" data-live-id="{int(live_id)}">'
        f'<script type="application/json" class="dc-live-src">{enc}</script>'
        "</section>"
    )


class _LiveHtmlFlattener(HTMLParser):
    """Python-side flatten mirror (linear, not a regex): drop `<script>`
    elements entirely and strip `on*` attributes. Used to emit a NEUTRALIZED
    section on a document rebuild for a section no longer in the live
    registry. Fail-closed: any parser error yields "" (never un-flattened
    payload)."""

    _VOID = frozenset({
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._skip_depth = 0

    def text(self) -> str:
        return "".join(self._out)

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._out.append(html.escape(data, quote=False))

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "script":
            self._skip_depth += 1
            return
        if not self._skip_depth:
            self._out.append(self._start_tag(tag, attrs))

    def handle_startendtag(self, tag, attrs) -> None:
        if tag != "script" and not self._skip_depth:
            self._out.append(self._start_tag(tag, attrs))

    def handle_endtag(self, tag) -> None:
        if tag == "script":
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if not self._skip_depth and tag not in self._VOID:
            self._out.append(f"</{tag}>")

    @staticmethod
    def _start_tag(tag, attrs) -> str:
        kept = []
        for k, v in attrs:
            if k.lower().startswith("on"):
                continue
            if v is None:
                kept.append(f" {k}")
            else:
                kept.append(f' {k}="{html.escape(v, quote=True)}"')
        return f"<{tag}{''.join(kept)}>"


def _flatten_live_html(payload_html: str) -> str:
    """Neutralize a live payload for static re-emission (scripts + on* gone)."""
    parser = _LiveHtmlFlattener()
    try:
        parser.feed(payload_html)
        parser.close()
        return parser.text()
    except Exception:
        logger.debug("live flatten parse failed", exc_info=True)
        return ""


def _live_flattened_section_html(live_id: int, payload_html: str) -> str:
    return (
        f'<section class="live-section" data-live-id="{int(live_id)}">'
        f"{_flatten_live_html(payload_html)}</section>"
    )


# Spec §7 huge-message cap.
_MAX_ROW_BYTES = 512 * 1024
_TRUNCATION_MARKER = " [truncated]"

_BASE_CSS = """
html { background: #1a1b26; height: 100%; }
body { background: #1a1b26; color: #a9b1d6; font-family: sans-serif;
       font-size: 14px; margin: 0; min-height: 100%; }
#transcript { padding: 8px; }
.message-row { margin-bottom: 10px; }
.agent-name { color: #7aa2f7; font-weight: bold; font-size: 12px; }
.role-user .agent-name { color: #9ece6a; }
/* SPEC-14 §2a.4: the card frame replaces SPEC-12 SP1's border-left (now the
   chrome + card border carry the visual identity). The old SPEC-12 comment
   ("border-left becomes the card frame") is superseded here. */
.agent-box { border-left: none; margin-bottom: 14px;
             transition: transform .15s ease, box-shadow .15s ease; }
.agent-box:hover { transform: translateY(-1px);
                   box-shadow: 0 3px 10px rgba(0,0,0,.35); }
/* SP1-audit BUG#3 correction (SPEC-12): the box element ITSELF carries
   role-user, so the header span.agent-name is still a DESCENDANT of a
   .role-user element and the OLD `.role-user .agent-name` rule STILL matches.
   This box-level rule is therefore REDUNDANT (kept for explicitness/intent;
   either rule styles the user header green). */
.agent-box.role-user .agent-name { color: #9ece6a; }
/* SPEC-14 §2a.4 chrome defaults; an agent color overrides via inline style.
   SPEC-56 §1: the chrome/card seam is FLATTENED to one visual card — chrome
   bg is transparent, the card carries the full border + radius (mock-up A). */
.agent-chrome { display: flex; align-items: center; gap: 8px; padding: 6px 10px; }
.agent-avatar { width: 24px; height: 24px; border-radius: 50%;
                background: #3b4261; color: #1a1b26; font-weight: bold;
                font-size: 12px; text-align: center; line-height: 24px;
                flex: none; }
.agent-card { border: 1px solid #3b4261; border-left-width: 4px;
              border-radius: 8px; padding: 4px 10px 8px;
              overflow: hidden; } /* SP1 audit: full-bleed payload bgs clip at the corners */
.agent-box.role-user .agent-avatar { background: #9ece6a; }
/* SPEC-56 §1: timestamps (header right) + shy copy button + user bubbles. */
.agent-stamp { color: #9b9bab; font-size: 10.5px; margin-left: auto;
               white-space: nowrap; }
.chat-copy-btn {
  background: transparent; border: 1px solid transparent; padding: 2px;
  border-radius: 6px; opacity: 0; display: inline-flex;
  align-items: center; justify-content: center; cursor: pointer;
  color: #c0caf5;
  transition: opacity .12s ease, background .12s ease, border-color .12s ease; }
.agent-box:hover .chat-copy-btn { opacity: .45; }
.agent-box:hover .chat-copy-btn:hover { opacity: 1; background: #2f334d;
                                         border-color: #3b4261; }
.chat-copy-btn svg { display: block; }
.chat-copy-check { display: none; }
.chat-copy-btn.copied { opacity: 1; color: #9ece6a; }
.chat-copy-btn.copied .chat-copy-icon { display: none; }
.chat-copy-btn.copied .chat-copy-check { display: block; }
.agent-box.role-user { max-width: 78%; margin-left: auto; }
/* PM tweak 2026-10-24: mirror the user bubble's inset on the agent side so
   the two column-edges interweave instead of both hugging the pane edge. */
.agent-box:not(.role-user) { max-width: 92%; margin-right: 6%; }
.agent-box.role-user .agent-card { border-color: #9ece6a;
                                    background: rgba(158,206,106,.08); }
pre { background: #16161e; padding: 6px; border-radius: 4px; }
code { font-family: monospace; }
pre.terminal { color: #c0caf5; }
.tok-kw { color: #c792ea; }
.tok-str { color: #c3e88d; }
.tok-com { color: #676e95; }
.tok-num { color: #f78c6c; }
.tok-op { color: #89ddff; }
.tok-fn { color: #82aaff; }
.tok-type { color: #ffcb6b; }
/* SPEC-13 SP2: agent-payload defaults. The agent-author policy (§2a) admits
   div/section/article/header/footer/aside/nav/figure, img/video, and button;
   these defaults keep an UNSTYLED payload readable (block containers don't
   collapse inline; media can't overflow the pane; buttons aren't black-on-
   black). No JS: button/details are inert toggles only (surface JS stays off). */
div, section, article, header, footer, aside, nav, figure { display: block; }
img, video { max-width: 100%; height: auto; border-radius: 4px; }
button { background: #2f334d; color: #c0caf5; border: 1px solid #3b4261;
         border-radius: 6px; padding: 4px 10px; }
"""

_TAG_STRIP_RE = re.compile(r"<[^>]*>")

# ── SPEC-17 SP1: document scroll (app-side evaluate_javascript) ───────────
#
# C-API PROBE (2026-10-07, xvfb, WebKit 6.0/GI 3.48.2): with
# `settings.set_enable_javascript(False)` (the ruling, kept), calling
# `evaluate_javascript(script, len, world_name=None, ...)` raises
# `WebKitJavascriptError: Cannot execute JavaScript in this document (699)`.
# The spec's "world_name may be None" was WRONG on this box — a None world
# resolves to the MAIN world, which is disabled. In a NAMED ISOLATED WORLD
# the app-side script DOES run while page content stays non-scriptable: a
# probe page with an inline `<script>window.__pwn=...</script>` reported
# `{pwn: null}` and `el.scrollTop = el.scrollHeight` moved the shared DOM
# (`{y:7408,max:7408}`). So the fix keeps JS off for CONTENT and evaluates in
# this isolated world. (Deviation from spec §SP1.1 recorded in the report.)
_DOC_WORLD = "develcakes-scroll"

# SPEC-17 SP1.2: the at-bottom apply script. `scrollingElement` is the
# document's scroll container; `scrollHeight` is its full height, so this
# lands on the newest row (the LAST body element — order is unchanged).
_BOTTOM_SCRIPT = (
    "(function () {"
    "  var el = document.scrollingElement || document.documentElement;"
    "  el.scrollTop = el.scrollHeight;"
    "})();"
)

# SPEC-14 §2a.2 security gate. NOTE the deviation: the spec writes the gate as
# `^#[0-9a-fA-F]{6}$`, but Python's `$` also matches BEFORE a trailing newline,
# so `"#16a34a\n"` would slip through a `.match()` + `$` form. The intent is
# "ONLY an exact six-hex-digit value may reach a style attribute" — `fullmatch`
# preserves that with no trailing-newline loophole.
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")


def _sanitize_color(value) -> str:
    """SPEC-14 §2a.2 — the color security gate.

    ONLY an exact six-hex-digit color may ever reach a style attribute:
    None/empty → "" ; ``#[0-9a-fA-F]{6}`` (whole string) → lowercased ;
    anything else → "" (drops to the CSS default). Agent colors are platform
    hex, but the surface must never embed an arbitrary attribute-sourced
    string into HTML.
    """
    if not value:
        return ""
    if _COLOR_RE.fullmatch(value):
        return value.lower()
    return ""


# SPEC-56 §3b: the shy copy button's inline SVGs — same visual language as
# the feed's copy icon (13px, stroke="currentColor").
_CHAT_COPY_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="13" height="13" '
    'viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="4.5" y="3" width="7.5" height="10" rx="1"/>'
    '<rect x="2" y="1" width="7.5" height="10" rx="1"/></svg>'
)
_CHAT_CHECK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="13" height="13" '
    'viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="3 8.5 6.5 12 13 4.5"/></svg>'
)


def _chat_copy_button_html() -> str:
    """The header copy button markup (agent bubbles only — see `_blocks_html`)."""
    return (
        '<button type="button" class="chat-copy-btn" title="Copy" aria-label="Copy">'
        f'<span class="chat-copy-icon">{_CHAT_COPY_SVG}</span>'
        f'<span class="chat-copy-check">{_CHAT_CHECK_SVG}</span>'
        "</button>"
    )


def _fmt_stamp(ts_value) -> str:
    """Format a row timestamp as ``Oct 23 · 14:02`` (local time).

    Rows are append-stamped with an ``isoformat()`` string; old persisted /
    pending rows may lack one, and a malformed value must never crash a
    render — any unparseable/missing input returns ``""`` (stamp omitted).
    """
    if not ts_value:
        return ""
    if isinstance(ts_value, str):
        try:
            parsed = datetime.fromisoformat(ts_value)
        except ValueError:
            return ""
    elif isinstance(ts_value, datetime):
        parsed = ts_value
    else:
        return ""
    return parsed.strftime("%b %d · %H:%M")


def _copy_text_to_clipboard(text: str) -> None:
    """Copy ``text`` to the system clipboard (GTK4 API). Main-thread only."""
    display = Gdk.Display.get_default()
    if display is None:
        return
    display.get_clipboard().set(text)


def _blocks_html(rows: list[dict], live: bool = False) -> str:
    """Render a row list to grouped agent-box HTML (the inner DOM of
    #transcript). Shared by the full document build (`_document`) and the
    SPEC-19 incremental injection path — one markup source, no fork.

    ``live`` is the surface's live-tier flag: when on, an agent bubble's
    header gains the copy button. When off the button is OMITTED entirely
    (a dead button on a non-scriptable document would be a false affordance).
    Stamps render whenever a row carries a ts; rows without one (old
    persisted/pending rows) simply omit the span — never a crash.
    """
    blocks = []
    i = 0
    n = len(rows)
    while i < n:
        row = rows[i]
        # SPEC-71 §2.5: placement branches on the row flag, never bare
        # live_id. Flagless legacy rows (pre-SPEC-71 tests/fixtures) keep
        # the SP2 verbatim top-level behaviour; flattened rows carry
        # live_placed=False → static grouped rows below. Fullbleed →
        # verbatim top-level; non-fullbleed live joins the same-agent run.
        if row.get("live_id") is not None and row.get("live_placed") is not False:
            if row.get("fullbleed") or row.get("live_placed") is not True:
                blocks.append(row["html"])
                i += 1
                continue
        agent = row.get("agent") or ""
        if not agent:
            blocks.append(
                f'<div class="message-row role-{row.get("role") or "system"}">'
                f'<div class="msg-body">{row["html"]}</div></div>'
            )
            i += 1
            continue
        # collect the run of same-agent rows — key on (agent, role) so an
        # agent displaying the literal name "You" (role "agent") can never
        # merge with the user's own rows (role "user") (SP1-audit BUG#1).
        role = row.get("role") or "system"
        j = i
        while (j < n and (rows[j].get("agent") or "") == agent
               and (rows[j].get("role") or "system") == role
               and not (rows[j].get("live_id") is not None
                        and rows[j].get("live_placed") is not False
                        and (rows[j].get("fullbleed")
                             or rows[j].get("live_placed") is not True))):
            j += 1
        body = "".join(
            f'<div class="message-row role-{rows[k].get("role") or "system"}">'
            f'<div class="msg-body">{rows[k]["html"]}</div></div>'
            for k in range(i, j)
        )
        name = html.escape(agent)
        # SP1-audit BUG#1: derive the box class from the row's ROLE, not the
        # display-name string — the name is not a user/agent discriminator.
        box_class = "role-user" if role == "user" else "role-agent"
        # SPEC-14 §2a.3: the PLATFORM draws the card chrome (avatar + name
        # header + card frame); the agent payload stays inside .agent-card.
        # Color rides the group — first non-empty row color wins (defensive).
        # User rows get NO inline color: `.role-user` supplies the green
        # identity via _BASE_CSS (agent-gate color never touches user DOM).
        color = ""
        if role != "user":
            for k in range(i, j):
                if rows[k].get("color"):
                    color = rows[k]["color"]
                    break
        initial = html.escape((agent[:1] or "?").upper())
        # SPEC-56 §3b: the inline color now paints the FULL card frame
        # (border-color), with the 4px left rail coming from CSS — never
        # inline. `_sanitize_color` gate untouched.
        card_style = f' style="border-color:{color}"' if color else ""
        avatar_style = f' style="background-color:{color}"' if color else ""
        name_style = f' style="color:{color}"' if color else ""
        # SPEC-56 §3a: stamp (right side of header) from the group's first
        # row ts; omitted gracefully when absent. Copy button only on agent
        # bubbles and only when the live tier is on.
        stamp_html = ""
        stamp = _fmt_stamp(rows[i].get("ts"))
        if stamp:
            stamp_html = f'<span class="agent-stamp">{stamp}</span>'
        # SPEC-71 §2.6: a box whose first row is live shows no copy button
        # (copy would yield the JSON payload source); prose-first boxes
        # keep it and copy prose only.
        _first_is_live = rows[i].get("live_placed") is True
        copy_html = _chat_copy_button_html() if (
            live and role != "user" and not _first_is_live) else ""
        blocks.append(
            f'<div class="agent-box {box_class}">'
            f'<div class="agent-chrome">'
            f'<span class="agent-avatar"{avatar_style}>{initial}</span>'
            f'<span class="agent-name"{name_style}>{name}</span>'
            f"{stamp_html}{copy_html}"
            f'</div>'
            f'<div class="agent-card"{card_style}>{body}</div></div>'
        )
        i = j
    return "".join(blocks)


def _document(rows: list[dict], live: bool = False) -> str:
    """Render rows as one full HTML document (the full-load path). The inner
    DOM is shared with the SPEC-19 injection path via `_blocks_html`.
    ``live`` is the surface's live-tier flag (passes through to the copy
    button emission)."""
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<style>{_BASE_CSS}</style></head><body>"
        "<div id=\"transcript\">" + _blocks_html(rows, live=live) + "</div></body></html>"
    )


def _cap_row_html(fragment: str) -> str:
    """Spec §7: truncate oversized rows to a BYTE budget with a marker.

    FIX 5 (SP3 audit BUG #5): slice BYTES, not chars — a char-slice of
    multi-byte content can exceed the budget ~4x; encode-slice-decode
    guarantees the cap (errors="ignore" drops a torn trailing codepoint).

    FIX D (SP3 audit r2): the marker's bytes are RESERVED inside the budget —
    slice + marker is ≤ _MAX_ROW_BYTES exactly, never the marker over it.
    """
    raw = fragment.encode("utf-8", errors="replace")
    if len(raw) > _MAX_ROW_BYTES:
        budget = _MAX_ROW_BYTES - len(_TRUNCATION_MARKER.encode("utf-8"))
        return raw[:budget].decode("utf-8", errors="ignore") + _TRUNCATION_MARKER
    return fragment


# ── SPEC-71 §2.2: declared interaction capabilities ────────────────────
_LIVE_REPORT_MAX_CONTROLS = 50
_LIVE_REPORT_MAX_VALUES = 50
_LIVE_REPORT_MAX_VALUE_CHARS = 200
_LIVE_EVENT_MAX_SERIALIZED = 2000


def _live_text_ok(text: str) -> bool:
    """Charset predicate (pinned): printable-or-space AND category-not-C."""
    return all(
        (ch.isprintable() or ch == " ")
        and not unicodedata.category(ch).startswith("C")
        for ch in text
    )


def _dup_rejecting_object(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


class _LiveDeclarationParser(HTMLParser):
    """Collect data-live-report declarations + data-fullbleed per element.

    Duplicate data-live-report attr on one element -> invalid (recorded).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.declarations: list[str] = []
        self.fullbleed = False
        self.invalid = False

    def handle_starttag(self, tag, attrs) -> None:
        names = [k.lower() for k, _v in attrs]
        if "data-fullbleed" in names:
            for k, v in attrs:
                if k.lower() == "data-fullbleed" and v == "1":
                    self.fullbleed = True
        vals = [v for k, v in attrs if k.lower() == "data-live-report"]
        if len(vals) > 1:
            self.invalid = True
        elif len(vals) == 1:
            self.declarations.append(vals[0] if vals[0] is not None else "")

    handle_startendtag = handle_starttag


def _validate_control_spec(name: str, spec: dict) -> dict:
    # SPEC-71 MEDIUM#4: empty name / empty values|actions lists are
    # degenerate (dead controls) — fail-whole via the caller's log path.
    if not isinstance(name, str) or not name:
        raise ValueError("control name must be non-empty")
    kinds = [k for k in ("values", "text", "actions") if k in spec]
    if len(kinds) != 1:
        raise ValueError(f"control {name!r}: exactly one kind required")
    kind = kinds[0]
    allowed = {"values", "one_shot"} if kind == "values" else \
        {"text", "one_shot"} if kind == "text" else \
        {"actions", "point", "one_shot"}
    if set(spec) - allowed:
        raise ValueError(f"control {name!r}: unknown keys {set(spec) - allowed}")
    if "one_shot" in spec and type(spec["one_shot"]) is not bool:
        raise ValueError(f"control {name!r}: one_shot must be bool")
    if kind == "values":
        vals = spec["values"]
        if not isinstance(vals, list) or len(vals) < 1 or len(vals) > _LIVE_REPORT_MAX_VALUES:
            raise ValueError(f"control {name!r}: values must be list 1..50")
        for v in vals:
            if not isinstance(v, str) or len(v) > _LIVE_REPORT_MAX_VALUE_CHARS:
                raise ValueError(f"control {name!r}: bad enum value")
        return {"kind": "values", "values": list(vals),
                "one_shot": spec.get("one_shot", True)}
    if kind == "text":
        t = spec["text"]
        if not isinstance(t, dict) or set(t) != {"max_chars", "charset"}:
            raise ValueError(f"control {name!r}: text spec shape")
        mc = t["max_chars"]
        if type(mc) is not int or not (0 < mc <= 500):
            raise ValueError(f"control {name!r}: max_chars pin")
        if t["charset"] != "printable":
            raise ValueError(f"control {name!r}: charset pin")
        return {"kind": "text", "max_chars": mc,
                "one_shot": spec.get("one_shot", False)}
    acts = spec["actions"]
    if not isinstance(acts, list) or len(acts) < 1 or len(acts) > _LIVE_REPORT_MAX_VALUES:
        raise ValueError(f"control {name!r}: actions must be list 1..50")
    for a in acts:
        if not isinstance(a, str) or len(a) > _LIVE_REPORT_MAX_VALUE_CHARS:
            raise ValueError(f"control {name!r}: bad action")
    if "point" in spec and type(spec["point"]) is not bool:
        raise ValueError(f"control {name!r}: point must be bool")
    return {"kind": "actions", "actions": list(acts),
            "point": bool(spec.get("point", False)),
            "one_shot": spec.get("one_shot", False)}


def _parse_live_declaration(payload_html: str) -> tuple[dict, bool]:
    """Union with duplicate-name detection (pre-overwrite)."""
    parser = _LiveDeclarationParser()
    try:
        parser.feed(payload_html)
        parser.close()
    except Exception:
        logger.warning("live declaration: parse failed — no controls declared",
                       exc_info=True)
        return {}, False
    fullbleed = parser.fullbleed
    if parser.invalid:
        logger.warning("live declaration: duplicate data-live-report attr "
                       "— no controls declared")
        return {}, fullbleed
    if not parser.declarations:
        return {}, fullbleed
    controls: dict = {}
    try:
        for raw in parser.declarations:
            doc = json.loads(raw, object_pairs_hook=_dup_rejecting_object)
            if not isinstance(doc, dict) or set(doc) != {"controls"}:
                raise ValueError("declaration must be exactly {controls: {...}}")
            specs = doc["controls"]
            if not isinstance(specs, dict) or len(specs) > _LIVE_REPORT_MAX_CONTROLS:
                raise ValueError("controls cap/type")
            for name, spec in specs.items():
                if name in controls:
                    raise ValueError(f"duplicate control {name!r}")
                controls[name] = _validate_control_spec(name, spec)
                if len(controls) > _LIVE_REPORT_MAX_CONTROLS:
                    raise ValueError("union controls cap")
    except Exception:
        logger.warning("live declaration invalid — no controls declared",
                       exc_info=True)
        return {}, fullbleed
    return controls, fullbleed


class ChatSurface(Gtk.Box):
    """WebKit-hosted chat transcript. One per chat tab, lazy webview.

    JS is OFF; windowing is a Python-side bounded deque with coalesced
    full-document re-renders (see module docstring for the JS-off-won
    deviation).
    """

    def __init__(self, window_max: int = 500,
                 live_bridge_approver=None, choice_sender=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._window_max = window_max
        self._rows: deque = deque(maxlen=window_max)
        self._stream_buffers: dict[str, list[str]] = {}
        # SPEC-19 SP2 §2.4: streamed live-fence placeholders (session_key → the
        # deque row dict shown as a code block until completion replaces it).
        self._stream_placeholders: dict[str, dict] = {}
        self._webview = None
        self._dirty = False
        self._render_pending = False
        self._rebuild_count = 0
        self._render_source = None
        self._destroyed = False
        # SPEC-19 SP1: live-JS prototype state (default OFF — see _live_js_enabled).
        self._live_js = _live_js_enabled()
        self._live_guard = None
        # SPEC-19 SP4: the two-phase action bridge. `_live_bridge` is the pure
        # LiveBridge (approver = the injected callback → window wires it to the
        # exec-approval card). Consequential calls are never executed here.
        # SPEC-20a: read_file is the read-only registry — the reader validates
        # and reads; the bridge only routes.
        self._live_bridge = LiveBridge(approver=live_bridge_approver)
        self._live_bridge.set_reader(read_local_image)
        # SPEC-71 §2.3 mechanism (b): resolved sender closure (captures
        # display_key at the factory) — NOT a factory. None → reports
        # refuse (canvas/None session also refuse in the reporter).
        self._choice_sender = choice_sender
        self._live_bridge.set_interaction_reporter(self._report_interaction)
        # id → (was the call still pending?) used to route disk-backed results
        # to the page. The poll drains __dcBridgeQueue.
        self._bridge_poll_source = None
        # Rows already injected into the live #transcript (incremental append);
        # the full-document load_html path re-renders from scratch instead.
        # Monotonic (SP2): `_row_seq` counts ALL rows ever appended; the deque
        # window can evict old rows, so an INDEX into it stalls once saturated.
        # `_injected_seq` is the watermark of the newest row present in the
        # live DOM; `_dom_row_count` bounds DOM growth (compaction trigger).
        self._row_seq = 0
        self._injected_seq = 0
        self._dom_row_count = 0
        self._needs_compact = False
        # SPEC-19 SP2 live-section registry: live_id (int, monotonic) → entry
        # {"row": <the deque row dict>, "payload": <raw live payload>}. Insertion
        # order = oldest-first, which the cap uses to evict. A row's `html`
        # holds its CURRENT markup (island while live, flattened once evicted).
        self._live_sections: dict[int, dict] = {}
        self._next_live_id = 1
        # SPEC-17 SP1: the DOCUMENT-scroll pending intent (the fix). SINGLE
        # slot — `(at_bottom: bool, y: float)`. Depends on the DOCUMENT
        # position, captured by a pre-load READ (SP1.1) and consumed by the
        # FINISHED handler (SP1.2) after each full-document reload. (The legacy
        # GTK-adjustment capture/restore was deleted in SPEC-58 §2b.)
        self._pending_scroll: tuple[bool, float] | None = None
        # SPEC-17 SP1.1 coalescing: True between issuing the pre-load READ and
        # its callback. The load is deferred to the callback, so an append
        # that arrives meanwhile must NOT issue a second read+load — it leaves
        # `_dirty` set, and the callback's FINISHED kick re-renders ("coalesced
        # appends still produce one load").
        self._read_in_flight = False
        # BUG#1 (audit fix, SPEC-17): True between issuing a full-document load
        # and its terminal event (FINISHED, or the failure signal). While set,
        # `_do_render` defers (sets `_dirty`) instead of issuing another
        # read+load — the queued-load race: a second load's read overwrites the
        # single `_pending_scroll` slot, so the FIRST load's FINISHED consumes
        # the SECOND's intent and the SECOND's FINISHED finds None → the reader
        # strands at the top of the newest document. Set in ONE place
        # (`_issue_load`); cleared on FINISHED and on `load-failed`.
        self._load_in_flight = False
        # ROUND 4 (spin latch): one-shot retry latch for the raising-load
        # re-queue (see `_issue_load`); cleared on a successful load, reset
        # on destroy.
        self._load_retry_pending = False
        self._load_changed_handler_id = 0
        self._load_failed_handler_id = 0
        # FIX ROUND 2 (Issue #3): a `scroll_to_latest()` that lands while a
        # pre-load READ is in flight must WIN over the stale position that read
        # captured. Set only while `_read_in_flight`; consumed (cleared) by the
        # read callback, which then keeps the (True, 0.0) bottom intent instead
        # of the stale y. Cleared on destroy too. (O(1) override flag — no new
        # state class.)
        self._scroll_override = False
        # FIX ROUND 2 (BUG#1b): `web-process-terminated` handler id (the crash
        # signal — reaches NEITHER FINISHED nor load-failed).
        self._web_process_handler_id = 0
        self.set_vexpand(True)
        self.set_hexpand(True)

    # ── internals ──
    def _ensure_webview(self):
        """Lazy: the webview is created on the first append."""
        if self._webview is None:
            self._webview = WebKit.WebView()
            _apply_canvas_color(self._webview)
            settings = self._webview.get_settings()
            # SPEC-19 SP1 (F1): with the live-JS flag ON the transcript runs
            # with JS enabled + the enforcement boundary attached; OFF keeps
            # the SPEC-06 ruling (JS off) byte-for-byte.
            #
            # SPEC-66 §2.11: ONE state — JS is enabled only BY the guard
            # attaching (in `_on_live_guard_compiled`), never here. Passing
            # `live` straight to `set_enable_javascript` could enable JS on a
            # view whose filter never compiles; the flag only says the user
            # WANTS live. So we disable now and let the attach flip it on.
            live = self._live_js
            settings.set_enable_javascript(False)
            if live:
                self._live_guard = LiveGuard()
                self._live_guard.compile(self._on_live_guard_compiled)
                # SPEC-56 §3c: mirror the feed surface's script-message bridge —
                # register the 'chat' handler on THIS webview's
                # UserContentManager. The bridge is what the page's copy button
                # talks to (window.webkit.messageHandlers.chat).
                try:
                    manager = self._webview.get_user_content_manager()
                    if manager.register_script_message_handler("chat"):
                        manager.connect(
                            "script-message-received::chat",
                            self._on_chat_script_message,
                        )
                    else:
                        logger.warning(
                            "chat surface: register_script_message_handler('chat') "
                            "returned False — copy button will not ship"
                        )
                except Exception:  # copy is optional; never wedge the surface
                    logger.exception("chat surface: could not register 'chat' message handler")
            # SPEC-17 SP1.2: connect `load-changed` ONCE, on this web view.
            # FINISHED is when the document is laid out and the post-load
            # scroll can be issued (SP1.2).
            self._load_changed_handler_id = self._webview.connect(
                "load-changed", self._on_load_changed
            )
            # BUG#1 (audit fix): the real failure signal clears the
            # `_load_in_flight` gate (WebKit 6.0 has no LoadEvent.FAILED —
            # probe-verified; `load-failed` is the failure mechanism).
            self._load_failed_handler_id = self._webview.connect(
                "load-failed", self._on_load_failed
            )
            # FIX ROUND 2 (BUG#1b): a web-process CRASH (or OOM kill) fires
            # `web-process-terminated` and reaches NEITHER `load-failed` NOR
            # FINISHED — without this handler `_load_in_flight` sticks True and
            # the surface defers every later render forever. Signal arity is
            # `(view, reason)` (probe-verified: WebKitWebView, reason is a
            # WebKit.WebProcessTerminationReason).
            self._web_process_handler_id = self._webview.connect(
                "web-process-terminated", self._on_web_process_terminated
            )
            # SPEC-58 §2b: the WebView mounts DIRECTLY into the surface box
            # (no ScrolledWindow wrapper — the surface IS the scroll owner).
            # Expand flags go on the WEBVIEW, not the surface (which already
            # has them from __init__) — a non-expanding child of a GtkBox
            # gets only its natural height, and a WebView's is 0px
            # (Debugger CRITICAL: blank chat pane, WEBVIEW_h=0 under xvfb).
            self._webview.set_vexpand(True)
            self._webview.set_hexpand(True)
            self.append(self._webview)
        return self._webview

    def _on_live_guard_compiled(self, content_filter) -> None:
        """SPEC-19 SP1: attach the enforcement boundary once the compiled
        filter is ready. FAIL-CLOSED: no filter → the guard refuses to attach;
        we log and leave the surface with JS OFF (never run live without the
        boundary).

        SPEC-66 §2.11: this callback is the ONLY place JS is turned on. The
        view is created with JS disabled (`_ensure_webview`), so a compile or
        attach failure simply leaves it off — there is no window in which the
        transcript runs script without a filter."""
        if (content_filter is None or self._live_guard is None
                or self._webview is None):
            logger.error(
                "live_guard: content-filter compile FAILED — disabling live JS "
                "(never run the transcript without the enforcement boundary)"
            )
            if self._webview is not None:
                try:
                    self._webview.get_settings().set_enable_javascript(False)
                except Exception:
                    logger.debug("live_guard: could not disable JS", exc_info=True)
            # SPEC-66 W3-audit HIGH #2: JS is OFF, so render-path selection
            # must agree. `_live_js` drives the incremental `_inject_new_rows`
            # path; leaving it True would eval into a JS-off view and render
            # NOTHING. Fall back to the full-document load_html path — the
            # same static degrade the feed surface documents.
            self._live_js = False
            self._live_guard = None
            return
        if not self._live_guard.attach(self._webview):
            logger.error("live_guard: attach returned False — disabling live JS")
            try:
                self._webview.get_settings().set_enable_javascript(False)
            except Exception:
                logger.debug("live_guard: could not disable JS", exc_info=True)
            self._live_js = False  # SPEC-66 W3-audit HIGH #2 (static fallback)
            self._live_guard = None
            return
        # Filter + nav lock are in place: ONLY now may script run.
        try:
            self._webview.get_settings().set_enable_javascript(True)
        except Exception:
            logger.error(
                "live_guard: could not enable JS after attach — surface stays "
                "static", exc_info=True)
            self._live_js = False  # SPEC-66 W3-audit HIGH #2 (static fallback)
            self._live_guard = None

    def _on_chat_script_message(self, manager, value) -> None:
        """SPEC-56 §3c: page-initiated copy bridge. Runs on the GTK main
        thread (the WebKit script-message signal). Unknown actions are
        ignored; copy/parse failures are logged, never raised (the bridge is
        a convenience, not a critical path)."""
        try:
            raw = value.to_json(0)
            data = json.loads(raw) if isinstance(raw, str) else None
        except Exception:  # bad payload must never wedge the surface
            logger.exception("chat copy payload was not JSON")
            return
        if not isinstance(data, dict):
            return
        action = data.get("action")
        if action != "copy":
            logger.debug("chat surface: ignoring unknown message action %r", action)
            return
        text = data.get("text")
        if not isinstance(text, str) or not text:
            return
        try:
            _copy_text_to_clipboard(text)
        except Exception:  # clipboard is best-effort
            logger.exception("chat surface: clipboard copy failed")

    def _load_html(self, doc: str) -> None:
        """The single load path (monkeypatch target for tests)."""
        self._ensure_webview().load_html(doc, "about:blank")

    # ── document scroll (SPEC-17 SP1) ──
    _BOTTOM_THRESHOLD = 80.0  # px — same threshold as the old scroll button

    def _do_render(self) -> bool:
        """Coalesced render — runs at most once per idle cycle.

        SPEC-17 SP1.1: BEFORE the load, capture the reader's DOCUMENT intent
        (at-bottom + y) into the single pending slot `_pending_scroll`, then
        load. (The legacy GTK-adjustment capture was deleted in SPEC-58 §2b.)
        """
        self._render_pending = False
        if self._destroyed:
            self._dirty = False
            return GLib.SOURCE_REMOVE
        if not self._dirty:
            return GLib.SOURCE_REMOVE
        if self._read_in_flight or self._load_in_flight:
            # A read OR a load is already in flight; its completion re-renders
            # this append:
            #   - `_read_in_flight`: the read callback loads the CURRENT rows
            #     (which include this append) and clears `_dirty`.
            #   - `_load_in_flight` (BUG#1): the FINISHED handler's dirty-kick
            #     re-renders. Issuing another read/load here would overwrite
            #     the single `_pending_scroll` slot (the queued-load race).
            # Leave `_dirty` set so this append is not dropped.
            self._dirty = True
            return GLib.SOURCE_REMOVE
        self._dirty = False
        self._rebuild_count += 1
        # SPEC-19 SP2 §2.3: a DOM/Python divergence (placeholder edit/removal,
        # or a flattened-evicted live section) forces a full-document reload —
        # the incremental path can only APPEND. Flatten evicted live sections
        # FIRST so the emitted document is already neutralized.
        if self._needs_compact:
            self._needs_compact = False
            self._reap_evicted_live()
            self._rebuild_live_document()
            return GLib.SOURCE_REMOVE
        # SPEC-19 SP1 (F1): with live JS ON and a document ALREADY loaded,
        # appends are INCREMENTAL — inject only the new row(s) via eval, no
        # full-document reload (live state survives). The initial load and the
        # compaction rebuild still use load_html (below / _on_scroll_read).
        if (self._live_js and self._webview is not None
                and self._injected_seq < self._row_seq):
            self._inject_new_rows()
            return GLib.SOURCE_REMOVE
        # SPEC-17 SP1.1: capture the DOCUMENT intent.
        if self._webview is None or self._live_js:
            # No web view yet, OR the live path's FIRST load — a fresh
            # surface's first paint lands at the bottom; no document to read.
            self._pending_scroll = (True, 0.0)
            self._injected_seq = self._row_seq
            self._dom_row_count = len(self._rows)
            self._issue_load(_document(list(self._rows), live=self._live_js))
            return GLib.SOURCE_REMOVE
        # A document is already loaded — read its position FIRST; the read
        # callback stores the intent and THEN loads (spec: do not load until
        # the read finishes or fails).
        self._read_in_flight = True
        self._document_eval(self._read_scroll_script(), self._on_scroll_read)
        return GLib.SOURCE_REMOVE

    def _rebuild_live_document(self) -> None:
        """Full-document reload for a live surface (compaction). The document
        emits inert islands for live sections and flattened markup for
        evicted ones; FINISHED then resurrects the STILL-LIVE sections.

        FOLLOW (SPEC-17 model, injection regime): the reader's DOCUMENT
        position is CAPTURED (read → `_on_scroll_read`) before the reload and
        applied at FINISHED — a compaction must not yank a mid-history reader
        to the bottom. This path is hit by streaming live-fence placeholder
        refreshes (`_update_stream_placeholder`), `end_stream` placeholder
        removal, and eviction/orphan compactions — all must honour the
        captured intent, never assume bottom.
        """
        self._injected_seq = self._row_seq
        self._dom_row_count = len(self._rows)
        if self._webview is not None:
            # Capture the DOCUMENT intent FIRST; the read callback issues the
            # load (SP1.1: do not load until the read finishes or fails).
            self._read_in_flight = True
            self._document_eval(self._read_scroll_script(), self._on_scroll_read)
            return
        # No document yet (placeholder churn before the first paint) — a
        # fresh first load lands at the bottom by construction.
        self._pending_scroll = (True, 0.0)
        self._issue_load(_document(list(self._rows), live=self._live_js))

    def _issue_load(self, doc: str) -> None:
        """BUG#1 (audit fix): the ONE place that arms `_load_in_flight` before
        a REAL load. Set here, NOT inside `_load_html` (the test monkeypatch
        seam), so the flag semantics survive monkeypatching. Every document
        load routes through this method.

        FIX ROUND 2 (BUG#1a): `_load_html` can RAISE (probe: `load_html(None,
        ...)` raises). The flag is armed BEFORE the call, so an escaping
        exception would leave it set forever → deterministic wedge. Catch it,
        clear the gate, log (house idle-callback discipline: an exception here
        would otherwise kill the render loop), and kick a re-render if a row is
        waiting so the append is not stranded.
        """
        self._load_in_flight = True
        try:
            self._load_html(doc)
            # ROUND 4 (spin latch): success clears the one-shot retry latch,
            # so the NEXT failure gets its own single retry.
            self._load_retry_pending = False
        except Exception:
            logger.exception("chat surface: document load raised")
            self._load_in_flight = False
            # ROUND 4 (spin latch): the re-queue is a ONE-SHOT retry. Round 3
            # re-queued UNCONDITIONALLY — a persistently-raising load re-fed
            # itself (~4,500 idle iterations/sec, probe-verified). Round 2's
            # `if self._dirty` never fired (call sites clear `_dirty` before
            # this call) and STRANDED the row instead. Both wrong. The latch
            # caps self-triggered retries at one; NEW rows arriving later
            # still re-queue normally (the latch only gates the except
            # branch's own kick).
            if not self._load_retry_pending:
                self._load_retry_pending = True
                self._schedule_render()

    def _inject_new_rows(self) -> None:
        """SPEC-19 SP1 F1: append the not-yet-injected rows incrementally.

        Only rows with `seq > _injected_seq` are injected; the document is NOT
        reloaded, so live DOM state survives appends. HTML is passed as a
        json.dumps string literal (never interpolated raw into JS). Injection
        is in the MAIN world (the loaded document's world) — live scripts run.

        Monotonic model (SP2): `_injected_seq` is a watermark over `seq`, NOT
        an index into the (evictable) deque — indices stall once the window
        saturates. If the deque evicted rows that were never injected (DOM
        would permanently retain orphan rows), force a compaction instead. A
        bounded DOM (`_dom_row_count`) triggers compaction too (bounded-memory
        invariant under the live path).

        SPEC-19 SP2: any live SECTIONS in the delta are injected as inert JSON
        islands; after injection lands, resurrection runs SCOPED to exactly
        those new ids (their inline scripts execute).
        """
        rows = list(self._rows)
        new_rows = [r for r in rows if r.get("seq", 0) > self._injected_seq]
        if not new_rows:
            self._injected_seq = self._row_seq
            return
        # Orphan guard: the oldest surviving row's seq must be exactly the
        # next-to-inject seq. Otherwise the deque dropped un-injected rows and
        # an incremental append cannot represent the DOM → compact. Also
        # compact once the DOM accumulates a SLACK of orphaned rows beyond the
        # deque window (bounded-memory invariant: DOM ≤ window + slack).
        oldest_seq = rows[0].get("seq", 0)
        if (oldest_seq > self._injected_seq + 1
                or self._dom_row_count > len(rows) + _DOM_COMPACT_SLACK):
            self._needs_compact = True
            self._schedule_render()
            return
        # SPEC-56 §3d: injection only runs on the live tier — pass the flag
        # so injected agent bubbles carry the copy button.
        html = _blocks_html(new_rows, live=True)
        self._injected_seq = new_rows[-1].get("seq", self._row_seq)
        self._dom_row_count += len(new_rows)
        live_ids = [r["live_id"] for r in new_rows if r.get("live_id") is not None]

        def _after_inject(_t):
            if live_ids and not self._destroyed:
                self._document_eval_main(
                    _live_resurrect_js(live_ids), lambda _x: None)
                # SPEC-19 SP4: a live section exists → start the bounded poll
                # (and drain immediately in case the section already called).
                self._schedule_bridge_poll()
                self._drain_bridge_queue()

        self._document_eval_main(
            _inject_script(html, self._BOTTOM_THRESHOLD), _after_inject)


    def _document_eval_main(self, script: str, callback) -> None:
        """Evaluate `script` in the document's MAIN world (live content world).
        Distinct from `_document_eval`, which runs in the isolated scroll world.
        """
        def _finish(view, result, _data):
            try:
                text = view.evaluate_javascript_finish(result).to_string()
            except Exception:  # noqa: BLE001 — any failure is a failed eval
                text = None
            callback(text)

        try:
            view = self._ensure_webview()
            view.evaluate_javascript(
                script, len(script.encode("utf-8")), None,
                None, None, _finish, None,
            )
        except Exception:
            logger.debug("chat surface: injection eval failed", exc_info=True)
            callback(None)

    # ── SPEC-19 SP4: the two-phase action bridge ──
    _LIVE_BRIDGE_POLL_MS = 500  # bounded poll while live sections exist

    def _drain_bridge_queue(self, _text=None) -> None:
        """Pull page-initiated bridge calls and dispatch them (no execution).

        Runs after each injection/resurrection eval AND on a bounded idle poll
        (500ms) while a live section exists. Polling (not a script-message
        handler) is chosen deliberately: no new WebKit surface is needed, and
        the queue is tiny (page-driven).
        """
        if not self._live_js or self._webview is None or self._destroyed:
            return

        def _got(text):
            if self._destroyed:
                return
            ids = []
            try:
                queued = json.loads(text) if text else []
            except (TypeError, ValueError):
                queued = []
            if not isinstance(queued, list):
                queued = []
            for item in queued:
                if not isinstance(item, dict):
                    continue
                method = item.get("method")
                params = item.get("params") or {}
                call_id = item.get("id")
                if not isinstance(method, str) or not isinstance(call_id, str):
                    continue
                # Consequential: {status:pending}; the page Promise stays open
                # until resolve_bridge_call. Read-only (SPEC-20a): the result
                # is already final and rides the SAME develcakes:result seam.
                result = self._live_bridge.dispatch(method, params)
                if method in READ_ONLY_METHODS or method in REPORT_METHODS:
                    self._dispatch_bridge_result(result)
                ids.append(call_id)
            if ids:
                self._schedule_bridge_poll()

        self._document_eval_main(
            "JSON.stringify(window.__dcBridgeQueue ? "
            "(function(){var q=window.__dcBridgeQueue;window.__dcBridgeQueue=[];"
            "return q;})() : [])",
            _got,
        )

    def _schedule_bridge_poll(self) -> None:
        """One bounded idle poll (idempotent — one pending at a time)."""
        if self._bridge_poll_source is not None or self._destroyed:
            return
        self._bridge_poll_source = GLib.timeout_add(
            self._LIVE_BRIDGE_POLL_MS, self._bridge_poll_tick
        )

    def _bridge_poll_tick(self) -> bool:
        self._bridge_poll_source = None
        if self._destroyed or not self._live_js:
            return GLib.SOURCE_REMOVE
        if not self._live_sections:
            return GLib.SOURCE_REMOVE  # no live sections → stop polling
        self._drain_bridge_queue()
        # Re-arm only while sections remain (self-limiting).
        if self._live_sections and not self._destroyed:
            self._schedule_bridge_poll()
        return GLib.SOURCE_REMOVE

    def resolve_bridge_call(self, call_id: str, ok: bool, data=None) -> None:
        """SPEC-19 SP4 resolution path: called by the window when the human
        resolves the approval card. Records the outcome and dispatches the
        `develcakes:result` event so the page's Promise resolves."""
        def _on_result(result):
            self._dispatch_bridge_result(result)

        self._live_bridge.resolve(call_id, ok, data, on_result=_on_result)

    def _report_interaction(self, params) -> dict:
        """SPEC-71 §2.2 reporter. Pinned order:
        0 size (re-serialized) → 1 strip → 2 section/control lookup
        (incl. spent) → 3 shape → 4 `/`/`@` refuse on stripped → deliver.
        Returns {"accepted": True} or {"accepted": False, "reason": str}.
        """
        def refuse(reason: str) -> dict:
            return {"accepted": False, "reason": reason}

        if not isinstance(params, dict):
            return refuse("report refused: params not an object")
        try:
            serialized = json.dumps(params) if params else "{}"
        except (TypeError, ValueError):
            return refuse("report refused: unserializable params")
        if len(serialized) > _LIVE_EVENT_MAX_SERIALIZED:
            return refuse("report refused: event too large")
        section = params.get("section")
        control = params.get("control")
        if not isinstance(section, str) or not isinstance(control, str) or not control:
            return refuse("report refused: missing section/control")
        entry = self._live_sections.get(section) if hasattr(self, "_live_sections") \
            else None
        # Section may be keyed by int live_id or str; try both. (Registry
        # keys are int; page sends str(section) convention — accept int str.)
        if entry is None:
            try:
                entry = self._live_sections.get(int(section))
            except (TypeError, ValueError):
                entry = None
        if entry is None:
            return refuse("report refused: unknown section")
        controls = entry.get("controls") or {}
        spec = controls.get(control)
        if spec is None:
            return refuse("report refused: undeclared control")
        row = entry.get("row") or {}
        kind = spec.get("kind")
        # Strip value/text fields first; all checks + delivery use stripped.
        raw_value = params.get("value")
        stripped = raw_value.strip() if isinstance(raw_value, str) else raw_value
        action = params.get("action")
        delivered = None
        if kind == "values":
            if not isinstance(stripped, str) or stripped not in spec.get("values", []):
                return refuse("report refused: value not declared")
            delivered = stripped
        elif kind == "text":
            if not isinstance(stripped, str):
                return refuse("report refused: text value required")
            if len(stripped) > spec.get("max_chars", 0):
                return refuse("report refused: text too long")
            if not _live_text_ok(stripped):
                return refuse("report refused: text charset")
            delivered = stripped
        elif kind == "actions":
            if not isinstance(action, str):
                return refuse("report refused: action required")
            act = action.strip()
            if act not in spec.get("actions", []):
                return refuse("report refused: action not declared")
            if spec.get("point"):
                pt = params.get("point")
                if not isinstance(pt, dict):
                    return refuse("report refused: point required")
                x, y = pt.get("x"), pt.get("y")
                bad = type(x) is not int or type(y) is not int or \
                    not (0 <= x <= 10000) or not (0 <= y <= 10000)
                if bad:
                    return refuse("report refused: bad point")
                delivered = f"{control}:{act} ({x},{y})"
            else:
                delivered = act
        else:
            return refuse("report refused: unknown control kind")
        # Rule 4: refuse command/mention-shaped deliveries (stripped).
        if isinstance(delivered, str) and delivered[:1] in ("/", "@"):
            return refuse("report refused: command-shaped value")
        # Empty delivery refuses (no message sent for blank text).
        if not delivered:
            return refuse("report refused: empty value")
        # SPEC-71 LOW#6: spent check AFTER shape/strip, per §2.2 pinned
        # order (0 size → 1 strip → 2 section/control → 3 shape → 4 slash;
        # spent gates delivery, after the shape verdict).
        spent = row.get("spent_controls") or []
        if control in spent:
            return refuse("report refused: control already spent")
        session_key = entry.get("session_key")
        # SPEC-71 LOW#7: non-str / empty session refuses.
        if not isinstance(session_key, str) or not session_key or \
                session_key.startswith(("canvas:", "welcome:")):
            return refuse("report refused: no session bound")
        sender = getattr(self, "_choice_sender", None)
        if not callable(sender):
            return refuse("report refused: no sender wired")
        try:
            sender(delivered)
        except Exception:
            logger.debug("live report: sender raised", exc_info=True)
            return refuse("report refused: delivery failed")
        # SPEC-71 MEDIUM#3: freeze spent only AFTER successful delivery —
        # a raising sender must not burn a one-shot control.
        if spec.get("one_shot"):
            spent_list = row.get("spent_controls")
            if not isinstance(spent_list, list):
                spent_list = []
                row["spent_controls"] = spent_list
            if control not in spent_list:
                spent_list.append(control)
        return {"accepted": True}

    def _dispatch_bridge_result(self, result: dict) -> None:
        """Eval the resolution into the page (CustomEvent + Promise resolve)."""
        if self._webview is None or self._destroyed:
            return
        script = _LIVE_BRIDGE_RESOLVE_JS.replace(
            "__DC_RESOLVE__", json.dumps(result)
        )
        self._document_eval_main(script, lambda _t: None)

    def _on_web_process_terminated(self, view, reason) -> None:
        """FIX ROUND 2 (BUG#1b, HIGH): a web-process crash/OOM-kill fires
        `web-process-terminated`, which reaches NEITHER `load-failed` NOR
        FINISHED (probe-verified: 2/5 robust trials wedged). Clear the gate so
        later renders are not deferred forever, and clear the stale intent — a
        crashed web process consumed nothing. Kick a re-render if a row is
        waiting (the WebView recovers on the next fresh load — probe-verified).

        Signal arity `(view, reason)`; `reason` is a
        `WebKit.WebProcessTerminationReason` (unused here).
        """
        self._load_in_flight = False
        self._pending_scroll = None
        if self._destroyed:
            return
        if self._dirty:
            self._schedule_render()

    # ── SPEC-17 SP1: document scroll ──
    def _read_scroll_script(self) -> str:
        """SP1.1 pre-load read. The threshold is `_BOTTOM_THRESHOLD`,
        interpolated as a NUMBER (`:g` → "80") — never a second literal."""
        return (
            "(function () {"
            "  var el = document.scrollingElement || document.documentElement;"
            "  var y = el.scrollTop || 0;"
            "  var max = Math.max(0, el.scrollHeight - el.clientHeight);"
            f"  var atBottom = (max - y) <= {self._BOTTOM_THRESHOLD:g};"
            "  return JSON.stringify({y: y, atBottom: atBottom});"
            "})();"
        )

    def _scroll_to_script(self, y: float) -> str:
        """SP1.2 reading-preserve apply. `y` is formatted by PYTHON as a
        number — never a string interpolated from the page."""
        return (
            "(function () {"
            "  var el = document.scrollingElement || document.documentElement;"
            f"  el.scrollTop = {y!r};"
            "})();"
        )

    @staticmethod
    def _parse_scroll_read(text) -> tuple[bool, float]:
        """SP1.1: parse the read payload. ANY exception, timeout (missing
        callback → text None), or malformed payload → (True, 0.0)."""
        try:
            data = json.loads(text)
            return (bool(data["atBottom"]), float(data["y"]))
        except (TypeError, ValueError, KeyError):
            return (True, 0.0)

    def _on_scroll_read(self, value_text) -> None:
        """Read callback (SP1.1): store the intent, THEN load.

        Clears `_dirty` at LOAD time (mirroring `_do_render`'s synchronous
        path): the load below includes every row currently in `self._rows`,
        including any appended during the async read gap. Only an append
        AFTER this load (before FINISHED) re-sets `_dirty` and gets the
        SP1.2 re-render kick — so a coalesced batch still produces one load.

        FIX ROUND 2 (Issue #3): if `scroll_to_latest()` was pressed while this
        read was in flight, the read's (stale) position must NOT clobber the
        user's "go to latest" intent — honour the override and keep the armed
        `(True, 0.0)` bottom intent (the next FINISHED then applies
        `_BOTTOM_SCRIPT`).
        """
        self._read_in_flight = False
        if self._scroll_override:
            self._scroll_override = False  # consumed — keep the armed intent
            # ROUND 3 (closure audit BUG#1): the override protects an intent
            # that a crash may have cleared (`_on_web_process_terminated`
            # clears `_pending_scroll` but not the override). Self-heal to the
            # bottom intent — the button always wins (SP1.3 ruling).
            if self._pending_scroll is None:
                self._pending_scroll = (True, 0.0)
        else:
            self._pending_scroll = self._parse_scroll_read(value_text)
        if self._destroyed:
            return
        self._dirty = False
        self._issue_load(_document(list(self._rows), live=self._live_js))

    def _on_load_changed(self, view, event) -> None:
        """SP1.2: apply the captured intent when the load FINISHES.

        We use the intent CAPTURED BEFORE the load — never the position read
        now (the load has already forced the document to the top; reading it
        here is exactly the bug).
        """
        if event != WebKit.LoadEvent.FINISHED:
            return
        if self._destroyed:
            return
        # BUG#1: the load reached its terminal event — release the gate so a
        # deferred append can re-render. Cleared BEFORE the dirty-kick so the
        # kicked render is not itself gated.
        self._load_in_flight = False
        # SPEC-56 §3c: install the ONE delegated copy listener (install-once
        # per document, bridge-gated inside the script) on the live tier —
        # independent of whether live sections exist (the button ships on any
        # live document). The document is laid out and scriptable here.
        if self._live_js:
            self._document_eval_main(_CHAT_COPY_JS, lambda _t: None)
        # SPEC-19 SP2: a full-document (re)load re-emits live sections as
        # INERT JSON islands — resurrect every STILL-LIVE section now (the
        # load wiped the previous document's scripts + timer registry). Runs
        # in the MAIN world; scoped to the live registry's ids.
        if self._live_js and self._live_sections:
            self._document_eval_main(
                _live_resurrect_js(list(self._live_sections.keys())),
                lambda _t: None,
            )
            # SPEC-19 SP4: live sections present after reload → keep polling.
            self._schedule_bridge_poll()
        pending = self._pending_scroll
        if pending is not None:
            at_bottom, y = pending
            if at_bottom and self._live_js and self._live_sections:
                # Resurrection (above) re-runs section timers → heights
                # re-animate AFTER this apply. Keep the bottom pinned through
                # the regrowth window (probe R7 — 960px drift without this).
                script = _bottom_and_settle_script(self._BOTTOM_THRESHOLD)
            else:
                script = _BOTTOM_SCRIPT if at_bottom else self._scroll_to_script(y)
            self._document_eval(script, lambda _text: None)
            self._pending_scroll = None
        # BUG#2 (audit fix round 2): the dirty-kick must run REGARDLESS of the
        # intent's presence — with `pending=None, dirty=True` (e.g. a
        # load-failed that never applied an intent) the row would otherwise
        # render only on a FUTURE append (delayed, not lost).
        if self._dirty:
            self._schedule_render()

    def _on_load_failed(self, view, event, uri, error) -> None:
        """BUG#1 wedge guard: a load that FAILS never reaches FINISHED.

        Without releasing the gate here, one load error leaves `_load_in_flight`
        True forever and every later render defers → the surface wedges (no new
        content ever renders).

        NOTE (deviation from the phase instructions): the instructions name
        `WebKit.LoadEvent.FAILED`, but WebKit 6.0 has NO such LoadEvent member
        (only STARTED/REDIRECTED/COMMITTED/FINISHED — probe-verified). The real
        failure mechanism is this `load-failed` SIGNAL, connected once in
        `_ensure_webview`.

        FIX ROUND 2 (BUG#1c): do NOT clear `_pending_scroll` here. On the real
        API a failed *navigation*'s `load-failed` is immediately followed by
        FINISHED (probe CASE B), which must still consume the pre-load intent;
        clearing it here made that FINISHED apply NOTHING (probe D: intent
        `(True, 900)` → applies=0). The gate is still cleared (harmless, and
        correct for a load that genuinely never finishes).
        """
        self._load_in_flight = False
        if self._destroyed:
            return
        if self._dirty:
            self._schedule_render()

    def _document_eval(self, script: str, callback) -> None:
        """SP1 seam — the ONE place that touches the WebKit C API.

        Runs `script` in a NAMED ISOLATED WORLD (`_DOC_WORLD`) and hands
        `callback` the value's string form, or None on any failure. Page
        JavaScript stays OFF (`set_enable_javascript(False)`); the isolated
        world is what makes app-side evaluation legal (C-API probe note at
        the top of this module). Tests monkeypatch THIS method.
        """
        def _finish(view, result, _data):
            try:
                text = view.evaluate_javascript_finish(result).to_string()
            except Exception:  # noqa: BLE001 — any failure is a failed read
                text = None
            callback(text)

        try:
            view = self._ensure_webview()
            view.evaluate_javascript(
                script, len(script.encode("utf-8")), _DOC_WORLD,
                None, None, _finish, None,
            )
        except Exception:
            logger.debug("evaluate_javascript failed", exc_info=True)
            callback(None)

    def scroll_to_latest(self) -> None:
        """SP1.3: the scroll-to-bottom button/API seam.

        ALWAYS arms the follow intent (the user pressed "go to latest" — the
        next append follows; a reader who wants to stop follows by scrolling
        up, which re-arms the tracker non-follow). Runs the bottom script now
        if a document is loaded; otherwise only stores the intent so the next
        FINISHED lands at the bottom.
        """
        self._pending_scroll = (True, 0.0)
        if self._read_in_flight:
            # FIX ROUND 2 (Issue #3): a pre-load READ is in flight and will
            # overwrite `_pending_scroll` with the STALE position it captured
            # when it completes. Arm the override so that callback keeps the
            # (True, 0.0) intent instead — the next FINISHED then applies
            # `_BOTTOM_SCRIPT` (the user's "go to latest" wins).
            self._scroll_override = True
        if self._webview is not None:
            # With live sections present the document may re-animate height
            # right after this — arm the settle tail together with the pin.
            script = (_bottom_and_settle_script(self._BOTTOM_THRESHOLD)
                      if (self._live_js and self._live_sections) else _BOTTOM_SCRIPT)
            self._document_eval(script, lambda _text: None)

    def _schedule_render(self) -> None:
        """Coalesce: at most one pending render at any time."""
        if self._destroyed:
            return
        self._dirty = True
        if self._render_pending:
            return
        self._render_pending = True
        self._render_source = GLib.idle_add(self._do_render)

    def _drain_renders(self) -> None:
        """Test hook: run the pending coalesced render synchronously."""
        if self._render_pending:
            self._do_render()

    # ── public API ──
    def append_message(self, role: str, html_fragment: str, agent_name: str | None = None,
                       agent_color: str | None = None,
                       ts: datetime | None = None) -> None:
        """Append one rendered (sanitized) HTML row; schedules a re-render.

        SPEC-14 §2a.1: `agent_color` is gated + FROZEN into the row at append
        time (deque rows re-render verbatim; `_document` stays pure — no
        color-map lookup at render time).

        SPEC-56 §3a: ``ts`` defaults to local "now" and is frozen into the
        row as an isoformat string; `_blocks_html` renders it as the header
        stamp (a caller passing None relies on the default stamp).
        """
        if self._destroyed:
            return
        if ts is None:
            ts = datetime.now(UTC).astimezone()
        self._append_row({
            "role": role if role in ("user", "agent", "system") else "system",
            "html": _cap_row_html(html_fragment),
            "agent": agent_name or "",
            "color": _sanitize_color(agent_color),
            "ts": ts.isoformat(),
        })

    def _append_row(self, row: dict) -> None:
        """Assign a monotonic seq and append (single append chokepoint)."""
        self._row_seq += 1
        row["seq"] = self._row_seq
        self._rows.append(row)
        self._schedule_render()

    # ── SPEC-19 SP2: the live tier ──
    def is_live_enabled(self) -> bool:
        """True when this surface runs the live tier (JS on + guard attached).

        The render handler branches on this to choose between the live append
        (T3) and the T2-static degrade (sanitize_agent_html) for a ```live
        fence. The flag is resolved at construction and is cleared to False by
        every `_on_live_guard_compiled` failure branch (SPEC-66 W3-audit HIGH
        #2) — after a guard failure this reports the EFFECTIVE state, so the
        surface degrades to the full-document path instead of injecting into a
        JS-off view.
        """
        return bool(self._live_js)

    def append_live(self, payload_html: str, agent_name: str | None = None,
                    agent_color: str | None = None, *, session_key=None,
                    fullbleed=False) -> int | None:
        """SPEC-19 SP2 §2.2 T3: append an agent ```live payload as a LIVE
        SECTION of #transcript.

        The payload travels as an inert JSON data island; the section is
        registered and (if the document is loaded) resurrected immediately.
        Unlike `append_message`, a live row carries `live_id` and its `html`
        is the island markup, re-emitted verbatim by `_blocks_html`.

        Cap (§4): appending past `_LIVE_SECTION_CAP` flattens the OLDEST live
        section FIRST (its scripts/on*/timers neutralized), then registers the
        new one. Bounded-memory invariant holds by construction.

        Returns the assigned live id (or None if the surface is destroyed).
        """
        if self._destroyed:
            return None
        live_id = self._next_live_id
        self._next_live_id += 1
        payload_html = _cap_row_html(payload_html)
        controls, payload_fullbleed = _parse_live_declaration(payload_html)
        # SPEC-71 §2.5: kwarg wins; either source may set fullbleed.
        eff_fullbleed = bool(fullbleed) or payload_fullbleed
        row = {
            "role": "agent",
            "html": _live_section_island_html(live_id, payload_html),
            "agent": agent_name or "",
            "color": _sanitize_color(agent_color),
            "live_id": live_id,
            "fullbleed": eff_fullbleed,
            "live_placed": True,
            "spent_controls": [],
        }
        self._append_row(row)
        self._live_sections[live_id] = {
            "row": row, "payload": payload_html, "controls": controls,
            "session_key": session_key, "fullbleed": eff_fullbleed}
        # Cap overflow: flatten oldest-first until within the cap.
        while len(self._live_sections) > _LIVE_SECTION_CAP:
            oldest = next(iter(self._live_sections))
            self._flatten_live_section(oldest, dom=True)
        return live_id

    def _reap_evicted_live(self) -> None:
        """Compaction: a live row that fell out of the deque window is no
        longer present in the rebuilt document — flatten its DOM section +
        deregister (it becomes plain static DOM)."""
        rows = list(self._rows)

        def _present(row) -> bool:
            return any(r is row for r in rows)

        for lid in list(self._live_sections.keys()):
            if not _present(self._live_sections[lid]["row"]):
                self._flatten_live_section(lid, dom=True)

    def _flatten_live_section(self, live_id: int, dom: bool = True) -> None:
        """F8/F9 full neutralization of ONE section.

        - JS (dom=True): remove its script nodes, strip every on* attribute,
          clear EXACTLY its recorded timers (original clear fns), deregister.
        - Python: rewrite the row's `html` to flattened section markup so any
          future full-document rebuild emits it INERT (no island, no scripts).

        A DOM flatten makes the Python row markup (island) DIVERGE from the
        DOM (flattened) — mark the surface for a compaction rebuild so the two
        re-converge on the next render.
        """
        entry = self._live_sections.pop(live_id, None)
        if entry is None:
            return
        payload = entry["payload"]
        entry["row"]["html"] = _live_flattened_section_html(live_id, payload)
        # SPEC-71 §2.5: clearing the row flag makes _blocks_html render
        # this as a STATIC grouped row (live_id retained, now inert).
        entry["row"]["live_placed"] = False
        if dom and self._webview is not None and not self._destroyed:
            self._document_eval_main(
                _live_flatten_js([live_id]), lambda _t: None
            )

    def stream_delta(self, session_key: str, text: str, agent_name: str | None = None) -> None:
        """Buffer a streaming delta — NOTHING renders until end_stream.

        REGISTER (SP3 audit r2, accepted class): pre-flush chunks accumulate
        unbounded until end_stream (P11 register item).

        SPEC-19 §2.4: when the accumulating text is a live fence IN PROGRESS
        (` ```live ` opener present), a plain CODE-BLOCK placeholder is shown —
        the live section is only created at COMPLETION (end_stream). This is
        the streaming rule; end_stream REPLACES the placeholder.
        """
        self._stream_buffers.setdefault(session_key, []).append(text)
        joined = "".join(self._stream_buffers[session_key])
        if self._live_js and self._looks_like_live_stream(joined):
            self._update_stream_placeholder(session_key, joined, agent_name)

    @staticmethod
    def _looks_like_live_stream(text: str) -> bool:
        return text.lstrip().lower().startswith("```live")

    def _update_stream_placeholder(self, session_key: str, joined: str,
                                   agent_name) -> None:
        """Render/refresh the streaming placeholder row (a code block) for a
        live-fence-in-progress. Idempotent per session — one placeholder row.

        Any change to an already-injected placeholder forces a compaction
        rebuild (the incremental path cannot edit an existing row's DOM).
        """
        body = html.escape(joined).replace("\n", "<br>")
        existing = self._stream_placeholders.get(session_key)
        if existing is None:
            row = {
                "role": "agent",
                "html": f'<pre class="stream-placeholder">{body}</pre>',
                "agent": agent_name or "",
                "color": "",
            }
            self._stream_placeholders[session_key] = row
            self._append_row(row)
        else:
            existing["html"] = f'<pre class="stream-placeholder">{body}</pre>'
            self._needs_compact = True
            self._schedule_render()

    def end_stream(self, session_key: str, agent_name: str | None = None) -> None:
        """Flush the buffered stream as ONE atomic message row.

        SPEC-19 §2.4: a completed live fence REPLACES its streaming
        placeholder with the live section (T3 path); anything else keeps the
        existing escaped-row behavior. Removing the placeholder row makes the
        DOM diverge from the deque → force a compaction rebuild so the
        placeholder disappears and the live section appears.
        """
        chunks = self._stream_buffers.pop(session_key, None)
        placeholder = self._stream_placeholders.pop(session_key, None)
        if placeholder is not None:
            try:
                self._rows.remove(placeholder)
            except ValueError:
                pass
            self._needs_compact = True
        if not chunks:
            if self._needs_compact:
                self._schedule_render()
            return
        joined = "".join(chunks)
        payload = live_fence(joined) if self._live_js else None
        if payload is not None:
            self.append_live(payload, agent_name=agent_name,
                             session_key=session_key)
            return
        # SPEC-56 §3a: end_stream stamps the flush time on the final row.
        self._append_row({
            "role": "agent",
            "html": _cap_row_html(html.escape(joined).replace("\n", "<br>")),
            "agent": agent_name or "",
            "color": "",
            "ts": datetime.now(UTC).astimezone().isoformat(),
        })

    def clear(self) -> None:
        """SPEC-19 SP4 follow-up (the /clear UI plane): empty the transcript
        in place — the surface STAYS mounted and renderable.

        Resets every content state: rows, live sections (timers cleared via
        the flatten path's registry — a dropped section must not tick), the
        two stream buffers, the injected-seq watermark and DOM counter (the
        incremental-injection bookkeeping), then issues a fresh empty
        document load. Deliberately NOT `close_session`-style: no tombstone,
        the tab keeps rendering (the "Cleared…" confirmation appends after).

        Idempotent; safe on a destroyed surface (no webview → state reset
        only, no eval).
        """
        if self._destroyed:
            return
        self._rows.clear()
        self._stream_buffers.clear()
        self._stream_placeholders.clear()
        # Live sections: drop their timers + registry (the DOM is about to be
        # replaced wholesale, but the TIMER REGISTRY is window-global — clear
        # it so no orphaned interval keeps ticking against a dead section id).
        if self._webview is not None and not self._destroyed and self._live_sections:
            self._document_eval_main(
                _live_flatten_js(list(self._live_sections.keys())),
                lambda _t: None,
            )
        self._live_sections.clear()
        self._next_live_id = 1
        self._injected_seq = 0
        self._dom_row_count = 0
        self._pending_scroll = None
        self._dirty = False
        # Fresh empty document (a real load, not an injection — the
        # incremental path can only append; from zero we must rebuild).
        self._issue_load(_document(list(self._rows), live=self._live_js))

    def load_unsanitized_full_document(self, html: str) -> None:
        """Load ``html`` as a full document via the RAW load path.

        WebView.load_html EXECUTES inline <script> tags — bypassing the
        sanitized row / markdown emitter entirely. Used by special tabs
        (e.g. the one-shot Welcome splash) that ship their own full HTML
        document. Resets stream/live state like clear(), then issues the
        raw load through ``_issue_load`` (arms the in-flight load gate and
        contains a raising ``_load_html``).
        """
        if self._destroyed:
            return
        self._rows.clear()
        self._stream_buffers.clear()
        self._stream_placeholders.clear()
        self._live_sections.clear()
        self._next_live_id = 1
        self._injected_seq = 0
        self._dom_row_count = 0
        self._pending_scroll = None
        self._dirty = False
        self._issue_load(html)

    def destroy(self) -> None:
        """Drop the webview (idempotent — twice-safe).

        FIX 2 (SP3 audit BUG #2): cancel the pending idle render — a queued
        rebuild fired AFTER destroy() in probe (recreating a webview via
        _ensure_webview inside the render path).

        FIX C (SP3 audit r2): source_remove is NON-RAISING on stale ids
        (GLib logs a critical warning and returns — probe-verified); the
        try/except below is belt-and-braces, not a RuntimeError shield.
        """
        self._destroyed = True
        if self._bridge_poll_source is not None:
            try:
                GLib.source_remove(self._bridge_poll_source)
            except RuntimeError:
                logger.debug("bridge poll source already fired — nothing to cancel")
            self._bridge_poll_source = None
        if self._render_source is not None:
            try:
                GLib.source_remove(self._render_source)
            except RuntimeError:
                logger.debug("render source already fired — nothing to cancel")
            self._render_source = None
        self._render_pending = False
        self._dirty = False
        self._stream_buffers.clear()
        self._stream_placeholders.clear()
        self._rows.clear()
        self._live_sections.clear()
        if self._webview is not None:
            # SPEC-19 SP1 audit BUG#1: detach the LiveGuard BEFORE tearing the
            # webview down. detach() removes the content filter + disconnects
            # the decide-policy handler; a leaked GObject handler against a
            # freed WebView segfaults (becomes a real crash on every chat-tab
            # close once SP2 flips the live-JS default ON). getattr discipline:
            # `_live_guard` may be absent on older/test instances.
            _guard = getattr(self, "_live_guard", None)
            if _guard is not None:
                try:
                    _guard.detach(self._webview)
                except Exception:
                    logger.debug("live_guard detach failed during destroy",
                                 exc_info=True)
                self._live_guard = None
            # SPEC-17 SP1.2: disconnect load-changed so a late FINISHED (mid-
            # load destroy) cannot issue a scroll script on a dead surface.
            if self._load_changed_handler_id:
                try:
                    self._webview.disconnect(self._load_changed_handler_id)
                except (TypeError, ValueError):  # already gone — non-fatal
                    logger.debug("load-changed handler already disconnected")
                self._load_changed_handler_id = 0
            # BUG#1: likewise disconnect load-failed.
            if self._load_failed_handler_id:
                try:
                    self._webview.disconnect(self._load_failed_handler_id)
                except (TypeError, ValueError):  # already gone — non-fatal
                    logger.debug("load-failed handler already disconnected")
                self._load_failed_handler_id = 0
            # FIX ROUND 2 (BUG#1b): disconnect web-process-terminated too — a
            # late crash signal on a dead surface must not schedule a render.
            if self._web_process_handler_id:
                try:
                    self._webview.disconnect(self._web_process_handler_id)
                except (TypeError, ValueError):  # already gone — non-fatal
                    logger.debug("web-process-terminated handler already disconnected")
                self._web_process_handler_id = 0
            self._webview = None
        # SPEC-17 SP1: the pending document intent is inert on a destroyed
        # surface (all its consumers guard on _destroyed) — clear for hygiene.
        self._pending_scroll = None
        self._read_in_flight = False
        self._load_in_flight = False
        self._scroll_override = False
        self._load_retry_pending = False


def create_chat_surface(window_max: int = 500, live_bridge_approver=None,
                        choice_sender=None):
    """Call-site factory: resolves the surface class at CALL time (tests
    monkeypatch the module's WebKit binding). This is the PRODUCTION entry:
    chat_render_handler._finalize mounts a surface through here. It is also
    a supported test monkeypatch seam (tests patch this symbol to inject a
    fake surface).

    SPEC-58 §2b PM decision Option A: when WebKit is unavailable there is
    NO fallback — the app fails at boot by design (a text-view fallback was
    retired in this step).

    SPEC-19 SP4: `live_bridge_approver` is threaded to the surface's
    LiveBridge (window wires it to the exec-approval card).
    """
    if WebKit is None:
        raise RuntimeError("chat requires WebKit")
    return ChatSurface(window_max, live_bridge_approver=live_bridge_approver,
                       choice_sender=choice_sender)
