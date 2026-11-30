"""jdoc#221: JDOCMUNCH_INDEX_CACHE_TTL releases an idle index with no further call.

Reported by @mmashwani with a weakref probe: past any idle time, a cached
index stayed alive until another cache call or process exit. The timer
design matches jcodemunch-mcp#1626.
"""

import gc
import json
import logging
import threading
import time
import weakref

import pytest

from jdocmunch_mcp.storage import doc_store as ds
from jdocmunch_mcp.storage.doc_store import INDEX_VERSION, DocStore


class _Index:
    pass


def _timers():
    return [t for t in threading.enumerate() if t.name == ds._IDLE_TIMER_NAME and t.is_alive()]


def _settle(timeout=2.0):
    """Wait for cancelled timer threads to exit."""
    end = time.monotonic() + timeout
    while len(_timers()) > 1 and time.monotonic() < end:
        time.sleep(0.01)


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    monkeypatch.delenv("JDOCMUNCH_INDEX_CACHE_TTL", raising=False)
    ds._index_cache_clear()
    yield
    ds._index_cache_clear()
    _settle()


def _put_tracked(key):
    released = threading.Event()
    obj = _Index()
    weakref.finalize(obj, released.set)
    ds._index_cache_put(key, obj)
    del obj
    gc.collect()
    return released


@pytest.mark.parametrize("raw", [None, "", "0", "-5", "abc", "nan", "inf", "-inf"])
def test_off_values_start_no_thread(monkeypatch, raw):
    if raw is not None:
        monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", raw)
    assert ds._index_cache_ttl_seconds() == 0.0
    released = _put_tracked(("off-index", 1))
    assert ds._index_cache_get(("off-index", 1)) is not None
    assert _timers() == []
    assert not released.wait(0.2), "a default install keeps today's behavior"


def test_idle_index_released_without_another_call(monkeypatch):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "0.3")
    released = _put_tracked(("idle-index", 1))
    assert len(_timers()) == 1
    # No cache call of any kind from here on.
    assert released.wait(10.0), "the idle timer must release the index on its own"
    end = time.monotonic() + 2.0
    while _timers() and time.monotonic() < end:
        time.sleep(0.01)
    assert _timers() == [], "an emptied cache keeps no timer"
    assert not ds._INDEX_CACHE and not ds._INDEX_CACHE_LAST_USED and not ds._INDEX_CACHE_ESTIMATES


def test_real_load_index_is_released(monkeypatch, tmp_path):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "0.3")
    index_path = tmp_path / "probe" / "synthetic.json"
    index_path.parent.mkdir()
    index_path.write_text(json.dumps({
        "repo": "probe/synthetic", "owner": "probe", "name": "synthetic",
        "indexed_at": "2026-11-29T00:00:00", "doc_paths": ["sample.md"],
        "doc_types": {".md": 1},
        "sections": [{"id": "probe:1", "title": "Synthetic", "doc_path": "sample.md"}],
        "index_version": INDEX_VERSION,
    }), encoding="utf-8")
    index = DocStore(str(tmp_path)).load_index("probe", "synthetic")
    assert index is not None
    released = threading.Event()
    weakref.finalize(index, released.set)
    del index
    gc.collect()
    assert released.wait(10.0)


def test_hit_restarts_the_interval(monkeypatch):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "100")
    key = ("hit-index", 1)
    ds._index_cache_put(key, _Index())
    with ds._INDEX_CACHE_LOCK:
        ds._INDEX_CACHE_LAST_USED[key] -= 90       # 90 s idle
    assert ds._index_cache_get(key) is not None    # hit at 90 s restarts it
    with ds._INDEX_CACHE_LOCK:
        assert ds._evict_idle_indexes_locked(100.0, time.monotonic() + 50) == 0
        assert ds._evict_idle_indexes_locked(100.0, time.monotonic() + 101) == 1


def test_path_eviction_leaves_no_callback_for_the_reloaded_entry(monkeypatch):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "0.5")
    key = ("same-path", 7)
    ds._index_cache_put(key, _Index())
    first_timer = ds._idle_timer
    time.sleep(0.3)
    ds._evict_index_cache("same-path")             # emptied: its timer is cancelled
    assert ds._idle_timer is None
    newer = _Index()
    ds._index_cache_put(key, newer)                # reloaded 0.3 s later
    assert ds._idle_timer is not first_timer
    time.sleep(0.35)                               # past the FIRST entry's deadline
    assert ds._index_cache_get(key) is newer, "an old deadline must not drop the newer entry"
    _settle()
    assert len(_timers()) <= 1


def test_clear_and_size_eviction_keep_one_timer(monkeypatch):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "30")
    for i in range(ds._INDEX_CACHE_MAXSIZE + 3):
        ds._index_cache_put((f"f{i}", 1), _Index())
    assert len(ds._INDEX_CACHE_LAST_USED) == ds._INDEX_CACHE_MAXSIZE
    _settle()
    assert len(_timers()) == 1
    ds._index_cache_clear()
    _settle()
    end = time.monotonic() + 2.0
    while _timers() and time.monotonic() < end:
        time.sleep(0.01)
    assert _timers() == [] and ds._idle_timer is None


def test_stale_callback_does_nothing(monkeypatch):
    """A superseded timer that still runs must not touch the cache."""
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "0.01")
    key = ("kept", 1)
    ds._index_cache_put(key, "V")
    with ds._INDEX_CACHE_LOCK:
        ds._idle_timer.cancel()
        ds._idle_timer = None
    time.sleep(0.05)
    ds._idle_timer_fired()                         # not the live timer: returns
    assert key in ds._INDEX_CACHE


def test_long_ttl_timer_survives(monkeypatch):
    """A TTL past threading.TIMEOUT_MAX (49.7 days on Windows) must not kill the timer."""
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", str(10 ** 8))
    ds._index_cache_put(("long", 1), _Index())
    time.sleep(0.2)
    assert ds._idle_timer is not None and ds._idle_timer.is_alive()


def test_failed_thread_start_never_fails_the_put(monkeypatch, caplog):
    monkeypatch.setenv("JDOCMUNCH_INDEX_CACHE_TTL", "5")

    def boom(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Timer, "start", boom)
    with caplog.at_level(logging.WARNING, logger=ds.__name__):
        ds._index_cache_put(("no-thread", 1), "V")
    assert ds._index_cache_get(("no-thread", 1)) == "V"
    assert ds._idle_timer is None
    assert "could not start the idle index-cache timer" in caplog.text
