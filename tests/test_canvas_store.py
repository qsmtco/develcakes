"""SPEC-72: utils/canvas_store + group_tools persist-on-success."""

import os
import threading

import pytest

from utils.canvas_store import (
    CANVAS_FILENAME_RE,
    canvases_dir,
    delete_canvas,
    list_canvases,
    read_canvas,
    save_canvas,
)


@pytest.fixture
def proj(tmp_path):
    return str(tmp_path)


def test_save_and_read_roundtrip_byte_identical(proj):
    html_doc = "<html><head><title>Hi</title></head><body>x</body></html>"
    meta = save_canvas(proj, "chess", html_doc)
    assert meta is not None
    assert meta["slug"] == "chess"
    assert meta["path"] == ".crabcakes/canvases/chess.html"
    assert meta["bytes"] == len(html_doc.encode())
    on_disk = os.path.join(canvases_dir(proj), "chess.html")
    with open(on_disk, encoding="utf-8") as fh:
        assert fh.read() == html_doc
    assert read_canvas(proj, "chess") == html_doc


def test_save_guard_order_never_raises(proj):
    assert save_canvas(None, "chess", "<p>x</p>") is None
    assert save_canvas("", "chess", "<p>x</p>") is None
    assert save_canvas(proj, "../evil", "<p>x</p>") is None
    assert save_canvas(proj, "Bad Slug", "<p>x</p>") is None
    assert save_canvas(proj, "chess", "") is None
    assert save_canvas(proj, "chess", None) is None
    assert read_canvas(None, "chess") is None
    assert delete_canvas("", "chess") is False
    assert list_canvases(None) == []


def test_save_writes_gitignore_entry_idempotently(proj):
    save_canvas(proj, "chess", "<p>1</p>")
    save_canvas(proj, "chess", "<p>2</p>")
    with open(os.path.join(proj, ".gitignore"), encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert ".crabcakes/canvases/" in lines
    assert lines.count(".crabcakes/canvases/") == 1


def test_gitignore_failure_never_fails_landed_save(proj, monkeypatch):
    import utils.feed_store as feed_store

    def boom(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(feed_store, "_ensure_gitignore_entry", boom)
    meta = save_canvas(proj, "chess", "<p>x</p>")
    assert meta is not None
    assert read_canvas(proj, "chess") == "<p>x</p>"


def test_list_order_title_and_skips(proj):
    save_canvas(proj, "alpha", "<html><head><title>Alpha &amp; Co</title></head></html>")
    save_canvas(proj, "beta-map", "<p>no title</p>")
    # Hand-planted litter must be skipped.
    store = canvases_dir(proj)
    with open(os.path.join(store, ".alpha.1.2.tmp"), "w") as fh:
        fh.write("junk")
    with open(os.path.join(store, "notes.txt"), "w") as fh:
        fh.write("junk")
    with open(os.path.join(store, "Bad Name.html"), "w") as fh:
        fh.write("junk")
    listed = list_canvases(proj)
    assert [m["slug"] for m in listed] == ["beta-map", "alpha"]
    by_slug = {m["slug"]: m for m in listed}
    assert by_slug["alpha"]["title"] == "Alpha & Co"
    assert by_slug["beta-map"]["title"] == "Beta Map"
    assert by_slug["alpha"]["path"] == ".crabcakes/canvases/alpha.html"


def test_list_missing_dir_creates_nothing(proj):
    assert list_canvases(proj) == []
    assert not os.path.exists(canvases_dir(proj))


def test_read_rechecks_size_cap(proj):
    big = "x" * (600 * 1024)
    store = canvases_dir(proj)
    os.makedirs(store)
    with open(os.path.join(store, "big.html"), "w") as fh:
        fh.write(big)
    assert read_canvas(proj, "big") is None
    # Still listed (size shown on the card).
    assert [m["slug"] for m in list_canvases(proj)] == ["big"]


def test_delete_idempotent_and_symlink_refused(proj):
    save_canvas(proj, "chess", "<p>x</p>")
    assert delete_canvas(proj, "chess") is True
    assert delete_canvas(proj, "chess") is True  # double-click race
    assert read_canvas(proj, "chess") is None

    save_canvas(proj, "link", "<p>real</p>")
    store = canvases_dir(proj)
    victim = os.path.join(proj, "victim.html")
    with open(victim, "w") as fh:
        fh.write("victim")
    os.unlink(os.path.join(store, "link.html"))
    os.symlink(victim, os.path.join(store, "link.html"))
    assert delete_canvas(proj, "link") is False
    assert read_canvas(proj, "link") is None
    with open(victim) as fh:
        assert fh.read() == "victim"


def test_escaping_symlink_dir_refused(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    proj = str(project)
    outside = tmp_path / "outside"
    outside.mkdir()
    crab = project / ".crabcakes"
    crab.mkdir()
    os.symlink(str(outside), str(crab / "canvases"))
    assert save_canvas(proj, "chess", "<p>x</p>") is None
    assert list_canvases(proj) == []
    assert read_canvas(proj, "chess") is None
    assert delete_canvas(proj, "chess") is False
    assert list(outside.iterdir()) == []


def test_symlinked_final_refused_on_save(proj):
    save_canvas(proj, "chess", "<p>real</p>")
    store = canvases_dir(proj)
    victim = os.path.join(proj, "victim.html")
    with open(victim, "w") as fh:
        fh.write("victim")
    os.unlink(os.path.join(store, "chess.html"))
    os.symlink(victim, os.path.join(store, "chess.html"))
    assert save_canvas(proj, "chess", "<p>evil</p>") is None
    with open(victim) as fh:
        assert fh.read() == "victim"


def test_concurrent_same_slug_saves_never_share_tmp(proj):
    results = []

    def worker(body):
        results.append(save_canvas(proj, "chess", body))

    threads = [threading.Thread(target=worker, args=(f"<p>{i}</p>",))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(r is not None for r in results)
    final = read_canvas(proj, "chess")
    assert final in {f"<p>{i}</p>" for i in range(8)}  # last-wins, never torn


def test_filename_re_covers_slugify_shapes():
    for good in ["chess.html", "a.html", "map-v3-final2.html", "a-1-b.html"]:
        assert CANVAS_FILENAME_RE.match(good), good
    for bad in [".hidden.html", "Bad.html", "a_b.html", "a..html", "x.tmp", "-a.html"]:
        assert not CANVAS_FILENAME_RE.match(bad), bad


# ── group_tools.canvas persist-on-success wiring ─────────────────────

@pytest.fixture
def wired_canvas(monkeypatch):
    import agent.group_tools as gt
    from agent.tools import ToolResult

    state = {"cb_result": ToolResult(success=True, output="opened canvas chess"),
             "saved_calls": []}
    monkeypatch.setattr(gt, "_canvas_cb",
                        lambda _sk, _slug, _html: state["cb_result"])
    monkeypatch.setattr(gt, "_canvas_saved_cb",
                        lambda meta: state["saved_calls"].append(meta))
    return gt, state


def test_persist_on_success_adds_saved_suffix(wired_canvas, proj):
    gt, state = wired_canvas
    result = gt.canvas("Chess", "<p>board</p>", project_path=proj)
    assert result.success is True
    assert result.output == (
        "opened canvas chess (saved to .crabcakes/canvases/chess.html)")
    assert read_canvas(proj, "chess") == "<p>board</p>"
    assert [m["slug"] for m in state["saved_calls"]] == ["chess"]


def test_no_write_on_failed_open(wired_canvas, proj):
    gt, state = wired_canvas
    from agent.tools import ToolResult
    state["cb_result"] = ToolResult(success=False, error="surface destroyed")
    result = gt.canvas("Chess", "<p>board</p>", project_path=proj)
    assert result.success is False
    assert not os.path.exists(canvases_dir(proj))
    assert state["saved_calls"] == []


def test_no_write_without_project(wired_canvas, proj):
    gt, _state = wired_canvas
    result = gt.canvas("Chess", "<p>board</p>", project_path="")
    assert result.success is True
    assert "(saved to" not in result.output
    assert not os.path.exists(canvases_dir(proj))


def test_storage_failure_never_fails_open(wired_canvas, proj, monkeypatch):
    gt, _state = wired_canvas
    import utils.canvas_store as store

    def boom(*_a, **_k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(store, "save_canvas", boom)
    result = gt.canvas("Chess", "<p>board</p>", project_path=proj)
    assert result.success is True
