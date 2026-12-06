"""jdoc#141: an incremental embed pass rewrote the whole sidecar to add rows.

With a matching identity and ``prune=False``, ``embed_sections`` started
``entries`` from every cached row, added this pass's vectors, and handed the
lot to ``cache.write``, a full atomic rewrite. That is the same key set an
append produces. The reporter measured 5.6 s on a 279 MB sidecar per run. The
pass now appends in that case. The rewrite still runs, unchanged, on an
identity rotation (#109), on ``prune=True`` (#107), and when no sidecar or no
readable row exists yet.

Reported by @LuigiNicaPRO (split from #140).
"""

from __future__ import annotations

import pytest

from jdocmunch_mcp.embeddings import cache as emb_cache
from jdocmunch_mcp.embeddings import provider as emb_provider

import json

DIM = 8


class _FakeProvider:
    def embed_texts(self, texts, task_type=None):
        return [[float(len(t) % 7) + 1.0] * DIM for t in texts]


class _Section:
    def __init__(self, hash_):
        self.content_hash = hash_
        self.title = "T"
        self.content = "body"
        self.summary = ""
        self.embedding = None


@pytest.fixture
def fake_provider(monkeypatch):
    prov = _FakeProvider()
    monkeypatch.setattr(emb_provider, "_get_provider", lambda: prov)
    monkeypatch.setattr(emb_provider, "get_provider_name", lambda: "fake")
    monkeypatch.setattr(emb_provider, "_provider_identity", lambda n: ("fake-model", DIM))
    return prov


def _embed(sections, tmp_path, **kwargs):
    return emb_provider.embed_sections(
        sections, owner="local", name="corpus", storage_path=str(tmp_path), **kwargs
    )


def _read_sidecar(tmp_path):
    header, out = None, {}
    for raw in _path(tmp_path).read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        e = json.loads(raw)
        if e.get("_header") is True:
            header = e
            continue
        out[e["hash"].rsplit("#", 1)[0]] = e["vector"]
    return header, out


def _path(tmp_path):
    return emb_cache._cache_path(str(tmp_path), "local", "corpus")


def test_matching_identity_appends_and_keeps_existing_bytes(tmp_path, fake_provider):
    _embed([_Section(f"h{i:03d}") for i in range(40)], tmp_path)
    before = _path(tmp_path).read_bytes()

    _embed([_Section("h007"), _Section("new1"), _Section("new2")], tmp_path)

    after = _path(tmp_path).read_bytes()
    assert after.startswith(before), "existing rows were rewritten, not appended to"
    _, rows = _read_sidecar(tmp_path)
    assert len(rows) == 42
    # h007 was a cache hit with an identical vector: not written twice.
    assert after[len(before):].count(b'"hash"') == 2


def test_preparation_retains_only_requested_vectors_with_existing_identity(
    tmp_path, fake_provider, monkeypatch
):
    """jdoc#234: observe the actual loaded cohort during real preparation."""
    sections = [_Section("wanted"), _Section("other"), _Section("later")]
    chars = emb_provider._embed_chars()
    keys = [emb_provider._embed_cache_key(section, embed_chars=chars) for section in sections]
    assert len(set(keys)) == 3
    vectors = [
        [0.25, -0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        [-4.0, 3.0, 0.0, 1.0, 2.0, 5.0, 6.0, 7.0],
        [9.0, 2.0, -1.0, 0.0, 4.0, 3.0, 8.0, 5.0],
    ]
    emb_cache.write(
        str(tmp_path), "local", "corpus", provider="fake", model="fake-model", dim=DIM,
        embed_chars=chars, entries=zip(keys, vectors),
    )
    previous_identity = emb_cache.identity(str(tmp_path), "local", "corpus")
    assert previous_identity is not None
    loaded_cohort = {}
    real_load = emb_cache.load

    def observe_loaded_data(*args, **kwargs):
        loaded = real_load(*args, **kwargs)
        loaded_cohort.update(loaded)
        return loaded

    monkeypatch.setattr(emb_cache, "load", observe_loaded_data)
    batch = emb_provider.prepare_embeddings(
        [sections[0]], owner="local", name="corpus", storage_path=str(tmp_path),
    )
    expected = {keys[0]: vectors[0]}
    assert loaded_cohort == expected
    assert sections[0].embedding == vectors[0]
    assert batch is not None
    assert batch.previous_identity == previous_identity
    assert batch.rows == expected


def test_matching_identity_does_not_call_write(tmp_path, fake_provider, monkeypatch):
    _embed([_Section(f"h{i:03d}") for i in range(10)], tmp_path)
    calls = []
    monkeypatch.setattr(emb_cache, "write", lambda *a, **kw: calls.append(1))
    _embed([_Section("new1")], tmp_path)
    assert calls == []


def test_cached_key_that_misses_is_rewritten_and_wins(tmp_path, fake_provider):
    """A key present in the sidecar can still be a MISS: an empty stored vector
    is falsy, so the pass re-embeds it. The append must write the new vector
    rather than skip the key as already present, or the vector is lost."""
    _embed([_Section(f"h{i:03d}") for i in range(10)], tmp_path)
    s = _Section("h003")
    key = emb_provider._embed_cache_key(s)
    emb_cache.append_rows(str(tmp_path), "local", "corpus", [(key, [])])

    _embed([s], tmp_path)

    reloaded = emb_cache.load(str(tmp_path), "local", "corpus",
                              provider="fake", model="fake-model", dim=DIM,
                              embed_chars=emb_provider._embed_chars())
    assert reloaded[key] and reloaded[key] == s.embedding


def test_torn_trailing_line_is_terminated_before_appending(tmp_path, fake_provider):
    _embed([_Section(f"h{i:03d}") for i in range(5)], tmp_path)
    p = _path(tmp_path)
    p.write_bytes(p.read_bytes() + b'{"hash": "torn", "vec')  # crash mid-row
    _embed([_Section("new1")], tmp_path)
    _, rows = _read_sidecar_tolerant(tmp_path)
    assert "new1" in rows, "the appended row was glued onto the torn fragment"


def _read_sidecar_tolerant(tmp_path):
    out = {}
    for raw in _path(tmp_path).read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not e.get("_header"):
            out[e["hash"].rsplit("#", 1)[0]] = e["vector"]
    return None, out


def test_prune_still_rewrites(tmp_path, fake_provider):
    _embed([_Section(f"h{i:03d}") for i in range(10)], tmp_path)
    _embed([_Section("h001"), _Section("h002")], tmp_path, prune=True)
    _, rows = _read_sidecar(tmp_path)
    assert set(rows) == {"h001", "h002"}


def test_identity_rotation_still_rewrites(tmp_path, fake_provider, monkeypatch):
    _embed([_Section(f"h{i:03d}") for i in range(10)], tmp_path)
    monkeypatch.setattr(emb_provider, "_provider_identity", lambda n: ("model-b", DIM))
    _embed([_Section("h001")], tmp_path)
    header, rows = _read_sidecar(tmp_path)
    assert header["model"] == "model-b"
    assert set(rows) == {"h001"}


def test_first_pass_writes_a_header(tmp_path, fake_provider):
    _embed([_Section("a"), _Section("b")], tmp_path)
    header, rows = _read_sidecar(tmp_path)
    assert header and header["model"] == "fake-model"
    assert set(rows) == {"a", "b"}
