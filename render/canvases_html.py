# render/canvases_html.py — canvas summary cards → HTML (SPEC-72).
#
# Pure. No GTK. Meta fields are our own store metadata, escaped — the
# canvas HTML itself is NEVER inlined into a card.
#
# The document script is a constant plus the epoch integer (stamped by
# the surface so the tab can drop stale-card clicks, audit BUG #7).

from __future__ import annotations

import html
from datetime import datetime

# Same number as the feed body limit (render/feed_html.py).
CANVAS_CARD_LIMIT = 2000

_ACCENTS = ("#7aa2f7", "#2ac3de", "#bb9af7", "#e0af68",
            "#9ece6a", "#f7768e", "#565f89")

CANVASES_CSS = """
html { background: #1a1b26; height: 100%; }
body { margin: 0; background: #1a1b26; color: #c0caf5;
       font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
       min-height: 100%; }
#canvases { display: grid; gap: 12px; padding: 12px;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); }
.canvas-card { background: #1f2335; border: 1px solid #3b4261;
  border-radius: 14px; padding: 14px; position: relative;
  box-shadow: 0 1px 3px rgba(0,0,0,.35); overflow: hidden;
  overflow-wrap: anywhere;
  transition: transform .15s ease, box-shadow .15s ease, border-color .15s ease; }
.canvas-card-enter { animation: canvas-card-in .35s ease-out; }
.canvas-card:hover { transform: translateY(-2px); border-color: #565f89;
  box-shadow: 0 6px 18px rgba(0,0,0,.45); }
@keyframes canvas-card-in { from { opacity: 0; } to { opacity: 1; } }
.canvas-card::before { content: ""; position: absolute; top: 0; left: 14px;
  right: 14px; height: 2px; border-radius: 0 0 2px 2px;
  background: var(--accent, #565f89); }
.canvas-title { font-weight: 600; margin: 4px 0 6px; }
.canvas-slug { display: inline-block; font-family: ui-monospace, monospace;
  font-size: 11px; color: var(--accent, #c0caf5);
  border: 1px solid var(--accent, #3b4261); border-radius: 999px;
  padding: 1px 8px; }
.canvas-meta { color: #9b9bab; font-size: 12px; margin: 6px 0 10px;
  display: flex; gap: 10px; flex-wrap: wrap; }
.canvas-actions { display: flex; gap: 8px; }
.canvas-btn { cursor: pointer; border-radius: 8px; padding: 5px 12px;
  font-size: 12px; border: 1px solid #3b4261; background: transparent;
  color: #c0caf5; }
.canvas-btn-open { background: #7aa2f7; border-color: #7aa2f7; color: #1a1b26;
  font-weight: 600; }
.canvas-btn-open:hover { background: #89b4f8; }
.canvas-btn-delete { color: #9b9bab; }
.canvas-btn-delete:hover { color: #f7768e; border-color: #f7768e; }
.canvas-empty { color: #9b9bab; padding: 24px; text-align: center; }
"""

# Static apart from %%EPOCH%% (replaced with an int; never card data).
CANVASES_SCRIPT_TEMPLATE = """
(function () {
  var bridge = window.webkit && window.webkit.messageHandlers
    && window.webkit.messageHandlers.canvases;
  var epoch = %%EPOCH%%;

  function post(obj) {
    if (bridge) bridge.postMessage(obj);
  }

  document.addEventListener("click", function (ev) {
    var node = ev.target;
    if (!node || !node.closest) return;
    var btn = node.closest("button[data-canvas-action]");
    if (!btn) return;
    post({
      action: btn.getAttribute("data-canvas-action"),
      slug: btn.getAttribute("data-canvas-slug"),
      epoch: epoch
    });
  });
})();
"""

_EMPTY = '<div class="canvas-empty">No canvases yet. Ask an agent to open one.</div>'


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _slug_title(slug: str) -> str:
    return slug.replace("-", " ").title()


def _human_size(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "?"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KiB"
    return f"{n / (1024 * 1024):.1f} MiB"


def _fmt_mtime(mtime_ns) -> str:
    try:
        return datetime.fromtimestamp(int(mtime_ns) / 1e9).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _accent(slug: str) -> str:
    return _ACCENTS[sum(slug.encode("utf-8")) % len(_ACCENTS)]


def render_canvas_card(meta: dict, *, revealed: bool = False) -> str:
    """One summary card. meta keys from canvas_store.list_canvases:
    slug, path, bytes, mtime_ns, title. All fields escaped."""
    slug = str(meta.get("slug") or "")
    title = meta.get("title") or _slug_title(slug)
    accent = _accent(slug)
    return (
        f'<article class="canvas-card canvas-card-enter" '
        f'style="--accent:{accent}" data-canvas-slug="{_esc(slug)}">'
        f'<span class="canvas-slug">{_esc(slug)}</span>'
        f'<div class="canvas-title">{_esc(title)}</div>'
        f'<div class="canvas-meta">'
        f'<span>{_esc(_human_size(meta.get("bytes")))}</span>'
        f'<span>{_esc(_fmt_mtime(meta.get("mtime_ns")))}</span>'
        f'</div>'
        f'<div class="canvas-actions">'
        f'<button class="canvas-btn canvas-btn-open" '
        f'data-canvas-action="open" data-canvas-slug="{_esc(slug)}">Open</button>'
        f'<button class="canvas-btn canvas-btn-delete" '
        f'data-canvas-action="delete" data-canvas-slug="{_esc(slug)}">Delete</button>'
        f'</div></article>'
    )


def render_canvases_document(metas: list[dict], epoch: int = 0) -> str:
    """Full document, newest first (input order preserved). Empty →
    empty-state div + CANVASES_SCRIPT (with the epoch stamped in)."""
    body = "".join(render_canvas_card(m) for m in metas) if metas else _EMPTY
    try:
        epoch_int = int(epoch)
    except (TypeError, ValueError):
        epoch_int = 0
    script = CANVASES_SCRIPT_TEMPLATE.replace("%%EPOCH%%", str(epoch_int))
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<style>{CANVASES_CSS}</style></head><body>"
        f'<div id="canvases">{body}</div><script>{script}</script>'
        "</body></html>"
    )
