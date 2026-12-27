"""SPEC-72: render/canvases_html.py (pure string assertions)."""

from render.canvases_html import (
    CANVAS_CARD_LIMIT,
    CANVASES_CSS,
    render_canvas_card,
    render_canvases_document,
)

META = {
    "slug": "chess",
    "path": ".crabcakes/canvases/chess.html",
    "bytes": 2048,
    "mtime_ns": 1798350748202108734,
    "title": "Chess Board",
}


def test_card_limit_matches_feed_budget():
    assert CANVAS_CARD_LIMIT == 2000


def test_card_renders_all_fields_escaped():
    meta = dict(META, title='<script>alert("x")</script> & <b>bold</b>',
                slug='evil"><img src=x>')
    out = render_canvas_card(meta)
    assert "&lt;script&gt;" in out
    assert "<script>alert" not in out
    assert 'data-canvas-slug="evil&quot;&gt;&lt;img src=x&gt;"' in out
    assert 'data-canvas-action="open"' in out
    assert 'data-canvas-action="delete"' in out
    assert "2.0 KiB" in out


def test_card_title_fallback_from_slug():
    meta = dict(META, slug="map-v3", title="")
    out = render_canvas_card(meta)
    assert "Map V3" in out


def test_document_empty_state_keeps_script():
    doc = render_canvases_document([], epoch=7)
    assert "No canvases yet" in doc
    assert "messageHandlers.canvases" in doc
    assert "var epoch = 7;" in doc


def test_document_preserves_input_order_and_stamps_epoch():
    doc = render_canvases_document([META], epoch=3)
    assert doc.index("canvas-card") < doc.index("Chess Board")
    assert "Chess Board" in doc
    assert "var epoch = 3;" in doc
    assert "epoch: epoch" in doc


def test_css_full_width_and_hover():
    assert "#canvases { display: flex; flex-direction: column;" in CANVASES_CSS
    assert "grid-template-columns:" not in CANVASES_CSS
    assert "#1f2335" in CANVASES_CSS
    assert "border-radius: 14px" in CANVASES_CSS
    assert "translateY(-2px)" in CANVASES_CSS
    assert "@keyframes canvas-card-in" in CANVASES_CSS
