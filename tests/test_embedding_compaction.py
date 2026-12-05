"""Reclaim removed corpus vectors without changing the live sidecar rows."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from jdocmunch_mcp.embeddings import provider
from jdocmunch_mcp.embeddings import cache
from jdocmunch_mcp.parser import parse_file
from jdocmunch_mcp.storage.doc_store import DocStore
from jdocmunch_mcp.tools.index_file import index_file
from jdocmunch_mcp.tools.index_local import index_local
from jdocmunch_mcp.tools.get_related_sections import get_related_sections
from jdocmunch_mcp.tools.get_toc import get_toc
from jdocmunch_mcp.tools.search_sections import search_sections


class _Provider:
    def embed_texts(self, texts, task_type=None):
        return [[1.0, 0.0] if "needle" in text else [0.0, 1.0] for text in texts]


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(provider, "_get_provider", lambda: _Provider())
    monkeypatch.setattr(provider, "get_provider_name", lambda: "fixture")
    monkeypatch.setattr(provider, "_provider_identity", lambda name: ("fixture", 2))
    monkeypatch.setenv("JDOCMUNCH_EMBED_CHARS", "2000")
    root = tmp_path / "docs"
    root.mkdir()
    (root / "guide.md").write_text("# Guide\n\nRetained needle instructions.\n")
    (root / "other.md").write_text("# Other\n\nOther retained instructions.\n")
    removed = root / "generated"
    removed.mkdir()
    (removed / "old.md").write_text("# Old\n\nObsolete generated content.\n")
    storage = tmp_path / "store"
    result = _index(root, storage, incremental=False)
    assert result["success"], result
    return root, storage


def _index(root, storage, **kwargs):
    return index_local(
        path=str(root), storage_path=str(storage), name="corpus",
        use_ai_summaries=False, use_embeddings=kwargs.pop("use_embeddings", True),
        **kwargs,
    )


def _sidecar(storage):
    return storage / "local" / "corpus.embeddings.jsonl"


def test_full_root_narrowing_retains_original_live_rows(corpus):
    root, storage = corpus
    index = DocStore(str(storage)).load_index("local", "corpus")
    live_hashes = {
        section["content_hash"] for section in index.sections
        if not section["doc_path"].startswith("generated/")
    }
    guide_hash = next(
        section["content_hash"] for section in index.sections
        if section["doc_path"] == "guide.md" and section["byte_end"] > section["byte_start"]
    )
    sidecar = _sidecar(storage)
    header, *rows = sidecar.read_bytes().splitlines(keepends=True)
    header = b" \t" + header.rstrip(b"\r\n") + b"\r\n"
    # Both readers accept suffix variants and duplicate rows, but disagree
    # about an empty last vector. Filtering must preserve those semantics.
    rows.extend([
        (f'{{ "hash": "{guide_hash}#old", "vector": [0.25, 1.0] }}\r\n').encode(),
        (f'{{"hash":"{guide_hash}#pv1-2000","vector":[1.0,0.0]}}\n').encode(),
        (f'{{"hash":"{guide_hash}#pv1-2000","vector":[]}}\n').encode(),
    ])
    sidecar.write_bytes(header + b"".join(rows))
    expected = header + b"".join(
        row for row in rows
        if json.loads(row)["hash"].rsplit("#", 1)[0] in live_hashes
    )
    before = search_sections(
        repo="local/corpus", query="needle", semantic_only=True,
        storage_path=str(storage),
    )

    result = _index(
        root, storage, extra_ignore_patterns=["/generated/**"], use_embeddings=False,
    )

    assert result["success"] and result["deleted"] == 1, result
    assert sidecar.read_bytes() == expected
    after = search_sections(
        repo="local/corpus", query="needle", semantic_only=True,
        storage_path=str(storage),
    )
    expected_results = [
        row for row in before["results"]
        if not row["doc_path"].startswith("generated/")
    ]
    assert expected_results
    assert [(row["id"], row["_score"]) for row in after["results"]] == [
        (row["id"], row["_score"]) for row in expected_results
    ]


def test_failed_rebuild_preserves_cached_semantic_neighbors(corpus, monkeypatch):
    root, storage = corpus
    (root / "peer.md").write_text("# Peer\n\nMore retained needle instructions.\n")
    assert _index(root, storage, incremental=False)["success"]
    (root / "new.md").write_text("# New\n\nAn uncached section.\n")

    class FailedProvider:
        def embed_texts(self, texts, task_type=None):
            raise RuntimeError("synthetic embedding failure")

    monkeypatch.setattr(provider, "_get_provider", lambda: FailedProvider())
    result = _index(root, storage, incremental=False)

    assert result["success"], result
    assert result["sidecars_skipped"]["embeddings"]["reason"] == "provider_error"
    toc = get_toc("local/corpus", path_glob="guide.md", storage_path=str(storage))
    subject_id = next(section["id"] for section in toc["sections"] if section["title"] == "Guide")
    related = get_related_sections(
        "local/corpus", subject_id, mode="semantic", storage_path=str(storage),
    )
    assert related["_meta"]["source"] == "sidecar"
    assert "Peer" in {neighbor["title"] for neighbor in related["semantic"]}


def test_concurrent_publication_keeps_inflight_exact_keys(corpus, monkeypatch):
    fcntl = pytest.importorskip("fcntl", reason="controlled POSIX lock interleaving")
    root, storage = corpus
    added = root / "generated" / "new.md"
    added.write_text("# New\n\nNewly published needle instructions.\n")
    appended = threading.Event()
    release = threading.Event()
    threads = {}
    real_open = Path.open
    real_flock = fcntl.flock

    class PausedAppend:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self.file.__enter__()

        def __exit__(self, *args):
            result = self.file.__exit__(*args)
            appended.set()
            assert release.wait(10), "narrowing did not reach the publication lock"
            return result

    def open_file(path, mode="r", *args, **kwargs):
        file = real_open(path, mode, *args, **kwargs)
        if (path == _sidecar(storage) and mode == "ab+"
                and threading.get_ident() == threads.get("writer")):
            return PausedAppend(file)
        return file

    def lock_file(fd, operation):
        if (threading.get_ident() == threads.get("narrowing")
                and operation == fcntl.LOCK_EX):
            # Probe the REAL lock before releasing the paused append. A writer
            # that owns its publication interval blocks this probe; otherwise
            # narrowing acquires first. Neither schedule needs a guessed sleep.
            try:
                real_flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            release.set()
        return real_flock(fd, operation)

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(fcntl, "flock", lock_file)

    def write_new():
        threads["writer"] = threading.get_ident()
        return index_file(file_path=str(added), storage_path=str(storage))

    def narrow():
        threads["narrowing"] = threading.get_ident()
        return _index(
            root, storage, extra_ignore_patterns=["/generated/**"],
            use_embeddings=False,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            writer = pool.submit(write_new)
            assert appended.wait(10), "the embedding append did not run"
            narrowing = pool.submit(narrow)
            assert writer.result(timeout=10)["success"]
            assert narrowing.result(timeout=10)["success"]
        finally:
            release.set()

    index = DocStore(str(storage)).load_index("local", "corpus")
    new_hash = next(
        section["content_hash"] for section in index.sections
        if section["doc_path"] == "generated/new.md"
        and section["byte_end"] > section["byte_start"]
    )
    # The save safety net can reconstruct #pv1, but not this exact cap salt.
    # Cache reuse therefore exposes a lost in-flight row even if query-time
    # rehydration still finds a safety-net vector for the bare content hash.
    stored = cache.load(
        str(storage), "local", "corpus", provider="fixture", model="fixture",
        dim=2, embed_chars=2000,
    )
    assert stored[f"{new_hash}#pv1-2000"] == [1.0, 0.0]

    settled = _index(root, storage, use_embeddings=False)
    assert settled["success"] and settled["deleted"] == 1, settled
    assert new_hash not in cache.stored_hashes(str(storage), "local", "corpus")


def test_failed_empty_scan_preserves_the_index_and_sidecar(corpus, monkeypatch):
    root, storage = corpus
    index_path = storage / "local" / "corpus.json"
    before = (index_path.read_bytes(), _sidecar(storage).read_bytes())
    real_scandir = os.scandir

    def deny_root(path):
        if Path(path) == root:
            raise PermissionError(13, "synthetic denied directory", str(root))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", deny_root)
    result = _index(root, storage, use_embeddings=False)

    assert not result["success"], result
    assert result["skip_counts"]["walk_error"] == 1
    assert (index_path.read_bytes(), _sidecar(storage).read_bytes()) == before


def test_partial_scan_failure_does_not_reclaim_vectors(corpus, monkeypatch):
    root, storage = corpus
    before = _sidecar(storage).read_bytes()
    real_scandir = os.scandir

    def deny_generated(path):
        if Path(path) == root / "generated":
            raise PermissionError(13, "synthetic denied directory", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", deny_generated)
    result = _index(root, storage, use_embeddings=False)

    assert result["success"] and not result["coverage_complete"], result
    assert result["skip_counts"]["walk_error"] == 1
    assert result["deleted"] >= 1
    assert _sidecar(storage).read_bytes() == before
    assert result["sidecars_skipped"]["embedding_compaction"]["reason"] == "compaction_declined"


def test_capped_scan_does_not_reclaim_vectors(corpus):
    root, storage = corpus
    before = _sidecar(storage).read_bytes()

    result = _index(root, storage, max_files=2, use_embeddings=False)

    assert result["success"] and result["truncated"], result
    assert result["deleted"] >= 1
    assert _sidecar(storage).read_bytes() == before
    assert result["sidecars_skipped"]["embedding_compaction"]["reason"] == "compaction_declined"


def test_compaction_replace_failure_preserves_vectors_and_reports_skip(corpus, monkeypatch):
    root, storage = corpus
    sidecar = _sidecar(storage)
    before = sidecar.read_bytes()
    real_replace = Path.replace

    def deny_replace(path, target):
        if target == sidecar:
            raise PermissionError("synthetic sidecar replacement failure")
        return real_replace(path, target)

    monkeypatch.setattr(Path, "replace", deny_replace)
    result = _index(
        root, storage, extra_ignore_patterns=["/generated/**"], use_embeddings=False,
    )

    assert result["success"] and result["deleted"] == 1, result
    assert result["sidecars_skipped"]["embedding_compaction"]["reason"] == "compaction_error"
    assert sidecar.read_bytes() == before
    assert list(sidecar.parent.glob("*.tmp")) == []


def _prepare_during_narrowing(corpus, monkeypatch, deny_restore=False):
    root, storage = corpus
    target = root / "generated" / "old.md"
    old_index = DocStore(str(storage)).load_index("local", "corpus")
    old_hash = next(
        section["content_hash"] for section in old_index.sections
        if section["doc_path"] == "generated/old.md" and section["byte_end"] > 0
    )
    target.write_text(target.read_text() + "## Added\n\nA late needle section.\n")
    preparing = threading.Event()
    release = threading.Event()

    class BlockingProvider(_Provider):
        def embed_texts(self, texts, task_type=None):
            if any("late needle" in text for text in texts):
                preparing.set()
                assert release.wait(10), "compaction waited on the embedding provider"
            return super().embed_texts(texts, task_type)

    monkeypatch.setattr(provider, "_get_provider", lambda: BlockingProvider())
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            writer = pool.submit(index_file, file_path=str(target), storage_path=str(storage))
            assert preparing.wait(10), "the provider did not receive the new section"
            narrowing = pool.submit(
                _index, root, storage, extra_ignore_patterns=["/generated/**"],
                use_embeddings=False,
            )
            assert narrowing.result(timeout=10)["success"]
            assert old_hash not in cache.stored_hashes(str(storage), "local", "corpus")
            if deny_restore:
                real_open = Path.open

                def deny_append(path, mode="r", *args, **kwargs):
                    if path == _sidecar(storage) and mode == "a":
                        raise PermissionError("synthetic cache-hit restoration failure")
                    return real_open(path, mode, *args, **kwargs)

                monkeypatch.setattr(Path, "open", deny_append)
        finally:
            release.set()
        result = writer.result(timeout=10)
        assert result["success"], result
    return old_hash, result


def test_preparation_allows_compaction_and_restores_evicted_cache_hits(corpus, monkeypatch):
    old_hash, _ = _prepare_during_narrowing(corpus, monkeypatch)
    _, storage = corpus

    stored = cache.load(
        str(storage), "local", "corpus", provider="fixture", model="fixture",
        dim=2, embed_chars=2000,
    )
    assert stored[f"{old_hash}#pv1-2000"] == [0.0, 1.0]


def test_failed_cache_hit_restoration_is_disclosed(corpus, monkeypatch):
    _, result = _prepare_during_narrowing(corpus, monkeypatch, deny_restore=True)
    _, storage = corpus
    assert result["sidecars_skipped"]["embeddings"]["reason"] == "write_error"
    assert cache.identity(str(storage), "local", "corpus")["model"] == "fixture"
    assert cache.stored_hashes(str(storage), "local", "corpus")


def test_stale_prepared_identity_cannot_replace_a_newer_sidecar(corpus, monkeypatch):
    root, storage = corpus
    target = root / "guide.md"
    target.write_text("# Guide\n\nA late needle update.\n")
    preparing = threading.Event()
    release = threading.Event()
    writer_thread = []

    class BlockingProvider(_Provider):
        def embed_texts(self, texts, task_type=None):
            preparing.set()
            assert release.wait(10), "the newer index did not publish"
            return super().embed_texts(texts, task_type)

    def get_provider():
        return BlockingProvider() if threading.get_ident() in writer_thread else _Provider()

    monkeypatch.setattr(provider, "_get_provider", get_provider)
    monkeypatch.setattr(
        provider, "_provider_identity",
        lambda name: ("fixture" if threading.get_ident() in writer_thread else "newer", 2),
    )

    def write_old_batch():
        writer_thread.append(threading.get_ident())
        return index_file(file_path=str(target), storage_path=str(storage))

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            writer = pool.submit(write_old_batch)
            assert preparing.wait(10), "the old provider did not prepare a batch"
            newer = pool.submit(_index, root, storage, incremental=False)
            assert newer.result(timeout=10)["success"]
            newer_bytes = _sidecar(storage).read_bytes()
        finally:
            release.set()
        result = writer.result(timeout=10)

    assert _sidecar(storage).read_bytes() == newer_bytes
    assert result["success"], result
    assert result["sidecars_skipped"]["embeddings"]["reason"] == "identity_changed"


def test_standalone_embedding_lock_failure_keeps_computed_return(corpus, monkeypatch):
    _, storage = corpus
    before = _sidecar(storage).read_bytes()
    sections = parse_file("# Later\n\nNew needle prose.\n", "later.md", "local/corpus")
    real_open = os.open

    def deny_lock(path, *args, **kwargs):
        if Path(path) == storage / "local" / "corpus.json.lock":
            raise PermissionError("synthetic lock failure")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_lock)
    result = provider.embed_sections(
        sections, owner="local", name="corpus", storage_path=str(storage),
    )

    assert result is sections
    assert all(section.embedding for section in sections)
    assert _sidecar(storage).read_bytes() == before
