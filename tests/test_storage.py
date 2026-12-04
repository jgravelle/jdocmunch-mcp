"""Tests for storage module."""

import threading
import pytest
from pathlib import Path

from jdocmunch_mcp.parser import parse_file
from jdocmunch_mcp.storage.doc_store import DocStore, DocIndex
from jdocmunch_mcp.storage.token_tracker import estimate_savings, cost_avoided, record_savings


SAMPLE_MD = """# Root

Intro content.

## Section A

Content for A.

### Subsection A1

Deep content.

## Section B

Content for B.
"""


def make_store(tmp_path):
    return DocStore(base_path=str(tmp_path))


def make_sections_and_files():
    sections = parse_file(SAMPLE_MD, "README.md", "test/repo")
    raw_files = {"README.md": SAMPLE_MD}
    doc_types = {".md": 1}
    return sections, raw_files, doc_types


class TestDocStore:
    def test_save_and_load(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()

        index = store.save_index("test", "repo", sections, raw_files, doc_types)
        assert index is not None
        assert index.repo == "test/repo"

        loaded = store.load_index("test", "repo")
        assert loaded is not None
        assert loaded.repo == "test/repo"
        assert len(loaded.sections) == len(sections)

    def test_section_content_retrieval(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        index = store.load_index("test", "repo")
        assert index is not None

        # Pick a non-empty section
        target = next((s for s in index.sections if s.get("title") == "Section A"), None)
        assert target is not None

        content = store.get_section_content("test", "repo", target["id"])
        assert content is not None
        assert "Content for A" in content

    def test_list_repos(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)
        repos = store.list_repos()
        assert len(repos) == 1
        assert repos[0]["repo"] == "test/repo"

    def test_delete_index(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)
        deleted = store.delete_index("test", "repo")
        assert deleted is True
        assert store.load_index("test", "repo") is None

    def test_atomic_write(self, tmp_path):
        """Save should leave no .tmp files on success."""
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)
        tmp_files = list(tmp_path.glob("*.tmp"))
        assert len(tmp_files) == 0

    def test_path_traversal_protection(self, tmp_path):
        """Unsafe doc paths should raise ValueError."""
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        raw_files["../../etc/passwd"] = "evil"
        with pytest.raises(ValueError):
            store.save_index("test", "repo", sections, raw_files, doc_types)

    def test_resolve_repo_slash(self, tmp_path):
        store = make_store(tmp_path)
        owner, name = store._resolve_repo("foo/bar")
        assert owner == "foo"
        assert name == "bar"

    def test_resolve_repo_bare(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("local", "myrepo", sections, raw_files, doc_types)
        owner, name = store._resolve_repo("myrepo")
        assert owner == "local"
        assert name == "myrepo"

    def test_resolve_repo_glob_injection(self, tmp_path):
        """Glob metacharacters in repo name should not match unintended repos."""
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("local", "realrepo", sections, raw_files, doc_types)
        # Passing "*" should not match realrepo via glob expansion
        owner, name = store._resolve_repo("*")
        # Falls back to ("local", "*") — not ("local", "realrepo")
        assert name != "realrepo"

    def test_directory_layout(self, tmp_path):
        """Index and content should be stored under base_path/owner/name."""
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("myowner", "myname", sections, raw_files, doc_types)
        assert (tmp_path / "myowner" / "myname.json").exists()
        assert (tmp_path / "myowner" / "myname").is_dir()

    def test_repo_slug_no_collision(self, tmp_path):
        """Different owner/name combos that share a flat slug must not collide."""
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("foo-bar", "baz", sections, raw_files, doc_types)
        store.save_index("foo", "bar-baz", sections, raw_files, doc_types)
        repos = store.list_repos()
        repo_ids = {r["repo"] for r in repos}
        assert "foo-bar/baz" in repo_ids
        assert "foo/bar-baz" in repo_ids

    def test_commit_metadata_exposes_repo_at_sha_when_certified(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        sha = "a" * 40
        store.save_index(
            "test", "repo", sections, raw_files, doc_types,
            head_sha=sha, sha_certified=True,
        )

        loaded = store.load_index("test", "repo")
        assert loaded.head_sha == sha
        assert loaded.sha_certified is True
        assert loaded.repo_at_sha == f"test/repo@{sha}"

        repos = store.list_repos()
        assert repos[0]["head_sha"] == sha
        assert repos[0]["sha_certified"] is True
        assert repos[0]["repo_at_sha"] == f"test/repo@{sha}"
        assert repos[0]["source_dirty"] is False

    def test_legacy_head_sha_without_certification_does_not_emit_repo_at_sha(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        sha = "a" * 40
        store.save_index("test", "repo", sections, raw_files, doc_types, head_sha=sha)

        loaded = store.load_index("test", "repo")
        assert loaded.head_sha == sha
        assert loaded.sha_certified is False
        assert loaded.repo_at_sha is None

        repos = store.list_repos()
        assert repos[0]["head_sha"] == sha
        assert repos[0]["sha_certified"] is False
        assert "repo_at_sha" not in repos[0]

    def test_repo_at_sha_resolves_only_matching_clean_index(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        sha = "a" * 40
        store.save_index(
            "test", "repo", sections, raw_files, doc_types,
            head_sha=sha, sha_certified=True,
        )

        assert store._resolve_repo(f"test/repo@{sha.upper()}") == ("test", "repo")
        assert store.load_index(*store._resolve_repo(f"test/repo@{'b' * 40}")) is None

        store.save_index(
            "test", "dirty", sections, raw_files, doc_types,
            head_sha=sha, source_dirty=True, sha_certified=True,
        )
        assert store.load_index(*store._resolve_repo(f"test/dirty@{sha}")) is None

    def test_repo_at_sha_miss_cannot_collide_with_real_index(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("local", "__repo_at_sha_not_found__", sections, raw_files, doc_types)

        owner, name = store._resolve_repo(f"local/missing@{'a' * 40}")
        assert store.load_index(owner, name) is None

        real = store.load_index(*store._resolve_repo("local/__repo_at_sha_not_found__"))
        assert real is not None
        assert real.repo == "local/__repo_at_sha_not_found__"


class TestDocIndexSearch:
    def setup_method(self):
        self.sections, _, _ = make_sections_and_files()
        self.index = DocIndex(
            repo="test/repo",
            owner="test",
            name="repo",
            indexed_at="2026-01-01",
            doc_paths=["README.md"],
            doc_types={".md": 1},
            sections=[s.to_dict() for s in self.sections],
        )

    def test_search_by_title(self):
        results = self.index.search("Section A")
        assert len(results) > 0
        assert any(r["title"] == "Section A" for r in results)

    def test_search_case_insensitive(self):
        results = self.index.search("section a")
        assert len(results) > 0

    def test_search_no_content_in_results(self):
        results = self.index.search("content")
        for r in results:
            assert "content" not in r

    def test_search_max_results(self):
        results = self.index.search("content", max_results=2)
        assert len(results) <= 2

    def test_search_empty_query(self):
        results = self.index.search("xyzzy_nonexistent_42")
        assert results == []


class TestTokenTracker:
    def test_estimate_savings(self):
        assert estimate_savings(1000, 200) == (1000 - 200) // 4
        assert estimate_savings(100, 200) == 0  # no negative savings

    def test_cost_avoided(self):
        ca = cost_avoided(1000, 5000)
        assert "cost_avoided" in ca
        assert "total_cost_avoided" in ca
        assert "claude_opus" in ca["cost_avoided"]

    def test_record_savings_thread_safety(self, tmp_path):
        """Concurrent record_savings calls must not lose increments."""
        n_threads = 20
        increment = 100
        errors = []

        def do_record():
            try:
                record_savings(increment, base_path=str(tmp_path))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=do_record) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        from jdocmunch_mcp.storage.token_tracker import get_total_saved
        total = get_total_saved(base_path=str(tmp_path))
        assert total == n_threads * increment


SAMPLE_MD2 = """# Root

Updated intro.

## Section A

Updated content for A.

## Section C

Brand new section.
"""


class TestIncrementalIndexing:
    def test_detect_no_changes(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        changed, new, deleted = store.detect_changes("test", "repo", raw_files)
        assert changed == []
        assert new == []
        assert deleted == []

    def test_detect_changed_file(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        current = {"README.md": SAMPLE_MD2}
        changed, new, deleted = store.detect_changes("test", "repo", current)
        assert "README.md" in changed
        assert new == []
        assert deleted == []

    def test_detect_new_and_deleted(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        current = {"GUIDE.md": SAMPLE_MD2}  # README.md removed, GUIDE.md added
        changed, new, deleted = store.detect_changes("test", "repo", current)
        assert "GUIDE.md" in new
        assert "README.md" in deleted
        assert changed == []

    def test_no_changes_returns_early(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        saved = store.save_index("test", "repo", sections, raw_files, doc_types)
        original_count = len(saved.sections)

        # No-op incremental save
        updated = store.incremental_save(
            owner="test", name="repo",
            changed_files=[], new_files=[], deleted_files=[],
            new_sections=[], raw_files={}, doc_types={},
        )
        assert updated is not None
        assert len(updated.sections) == original_count

    def test_incremental_save_changed_file(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        new_sections = parse_file(SAMPLE_MD2, "README.md", "test/repo")
        updated = store.incremental_save(
            owner="test", name="repo",
            changed_files=["README.md"], new_files=[], deleted_files=[],
            new_sections=new_sections,
            raw_files={"README.md": SAMPLE_MD2},
            doc_types={".md": 1},
        )
        assert updated is not None
        # Old README.md sections replaced by new ones
        titles = [s["title"] for s in updated.sections]
        assert "Section C" in titles   # new section from SAMPLE_MD2
        assert "Section B" not in titles  # only in SAMPLE_MD, not SAMPLE_MD2

    def test_incremental_save_deleted_file(self, tmp_path):
        store = make_store(tmp_path)
        # Index two files
        s1 = parse_file(SAMPLE_MD, "README.md", "test/repo")
        s2 = parse_file(SAMPLE_MD2, "GUIDE.md", "test/repo")
        raw = {"README.md": SAMPLE_MD, "GUIDE.md": SAMPLE_MD2}
        store.save_index("test", "repo", s1 + s2, raw, {".md": 2})

        # Delete GUIDE.md
        updated = store.incremental_save(
            owner="test", name="repo",
            changed_files=[], new_files=[], deleted_files=["GUIDE.md"],
            new_sections=[], raw_files={}, doc_types={},
        )
        assert updated is not None
        doc_paths = {s["doc_path"] for s in updated.sections}
        assert "GUIDE.md" not in doc_paths
        assert "README.md" in doc_paths
        assert "GUIDE.md" not in updated.doc_paths

    def test_incremental_content_retrievable(self, tmp_path):
        store = make_store(tmp_path)
        sections, raw_files, doc_types = make_sections_and_files()
        store.save_index("test", "repo", sections, raw_files, doc_types)

        new_sections = parse_file(SAMPLE_MD2, "README.md", "test/repo")
        store.incremental_save(
            owner="test", name="repo",
            changed_files=["README.md"], new_files=[], deleted_files=[],
            new_sections=new_sections,
            raw_files={"README.md": SAMPLE_MD2},
            doc_types={".md": 1},
        )

        # Section content must be retrievable after incremental update
        index = store.load_index("test", "repo")
        sec_c = next((s for s in index.sections if s["title"] == "Section C"), None)
        assert sec_c is not None
        content = store.get_section_content("test", "repo", sec_c["id"], _index=index)
        assert content is not None
        assert "Brand new section" in content


def _run_index_load_observation(case, tmp_path):
    """Run each coordination scenario in its own process-owned cache."""
    import json
    import os
    import subprocess
    import sys
    from jdocmunch_mcp.storage import doc_store

    source = Path(doc_store.__file__).resolve().parents[2]
    env = os.environ.copy()
    env.update(
        PYTHONPATH=str(source),
        PYTHONDONTWRITEBYTECODE="1",
        DOC_INDEX_PATH=str(tmp_path / "store"),
        JDOCMUNCH_INDEX_CACHE_TTL="0",
        JDOCMUNCH_SHARE_SAVINGS="0",
        JDOCMUNCH_PERF_TELEMETRY="0",
        JDOCMUNCH_DISABLE_STALENESS_CHECK="1",
    )
    command = (
        "import runpy,sys; "
        "scope=runpy.run_path(sys.argv[1]); "
        "scope['_observe_index_loads'](sys.argv[2],sys.argv[3])"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", command, str(Path(__file__).resolve()),
         case, str(tmp_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True,
        encoding="utf-8", timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _observe_index_loads(case, directory):
    """Observe real loads; hooks control scheduling and never replace results."""
    import asyncio
    import builtins
    import json
    import os
    from jdocmunch_mcp.storage import doc_store

    root = Path(directory)
    docs = root / "docs"
    docs.mkdir()
    original_text = "# Original\n\nOriginal body.\n"
    (docs / "README.md").write_bytes(original_text.encode("utf-8"))
    store = DocStore(str(root / "store"))
    target = root / "store" / "local" / "shared.json"

    def save(text):
        store.save_index(
            "local", "shared",
            parse_file(text, "README.md", "local/shared"),
            {"README.md": text}, {".md": 1},
            source_root=str(docs), corpus_selection="full",
        )

    save(original_text)
    # Keep legacy home-root lookup out of this process-owned fixture.
    (target.parent / "shared.embeddings.jsonl").write_text("", encoding="utf-8")
    if case == "rejection":
        data = json.loads(target.read_text(encoding="utf-8"))
        data["index_version"] = -1
        target.write_text(json.dumps(data), encoding="utf-8")

    owner_decoded = threading.Event()
    waiter_ready = threading.Event()
    release_owner = threading.Event()
    release_waiter = threading.Event()
    owner_done = threading.Event()
    waiter_done = threading.Event()
    controls = {
        owner_decoded, waiter_ready, release_owner, release_waiter,
        owner_done, waiter_done,
    }
    context = threading.local()
    main_thread = threading.get_ident()
    decodes = []
    loaded = []
    errors = []
    returns = {}
    synchronization = {}
    real_json_load = json.load
    real_open = builtins.open
    real_load_index = doc_store.DocStore.load_index
    real_wait = threading.Event.wait

    def observed_wait(event, *args, **kwargs):
        if getattr(context, "role", None) == "waiter" and event not in controls:
            waiter_ready.set()
        return real_wait(event, *args, **kwargs)

    def observed_open(path, *args, **kwargs):
        if (
            case == "generation"
            and getattr(context, "role", None) == "waiter"
            and isinstance(path, (str, Path))
            and Path(path).resolve() == target.resolve()
        ):
            waiter_ready.set()
            if not release_waiter.wait(5):
                raise RuntimeError("waiter open was not released")
        return real_open(path, *args, **kwargs)

    def observed_json_load(fp, *args, **kwargs):
        role = getattr(context, "role", None)
        if role is None or Path(getattr(fp, "name", "")).resolve() != target.resolve():
            return real_json_load(fp, *args, **kwargs)
        position = fp.tell()
        value = real_json_load(fp, *args, **kwargs)
        decodes.append({"role": role, "bytes": fp.tell() - position})
        if role == "owner":
            if case == "generation":
                # The decode is complete; do not hold a Windows replace lock.
                fp.close()
            owner_decoded.set()
            if not release_owner.wait(5):
                raise RuntimeError("owner decode was not released")
        else:
            waiter_ready.set()
        return value

    def observed_load_index(self, owner, name):
        if (owner, name) != ("local", "shared"):
            return real_load_index(self, owner, name)
        previous = getattr(context, "role", None)
        context.role = (
            "waiter" if (
                threading.get_ident() == main_thread
                if case == "sharing"
                else threading.current_thread().name == "cache-waiter"
            ) else "owner"
        )
        try:
            value = real_load_index(self, owner, name)
            loaded.append({
                "role": context.role,
                "identity": id(value) if value is not None else None,
                "titles": sorted({s["title"] for s in value.sections}) if value else [],
            })
            return value
        finally:
            context.role = previous

    def load(role, done):
        try:
            value = store.load_index("local", "shared")
            returns[role] = value is None
        except Exception as exc:
            errors.append(type(exc).__name__ + ": " + str(exc))
        finally:
            done.set()

    def release_when_waiter_arrives():
        synchronization["owner"] = owner_decoded.wait(5)
        synchronization["waiter"] = waiter_ready.wait(5)
        release_owner.set()

    async def public_calls():
        from jdocmunch_mcp import server

        args = {
            "path": str(docs), "name": "shared",
            "use_ai_summaries": False, "use_embeddings": False,
        }
        task = asyncio.create_task(server.call_tool("index_local", args))
        try:
            if not await asyncio.to_thread(owner_decoded.wait, 5):
                raise RuntimeError("public refresh did not decode the target")
            listing = await server.call_tool(
                "list_docs", {"repo": "local/shared", "limit": 1},
            )
            refresh = await asyncio.wait_for(task, 10)
            listing_data = json.loads(listing[0].text)
            refresh_data = json.loads(refresh[0].text)
            returns["public_success"] = (
                refresh_data.get("success") is True
                and listing_data.get("doc_count") == 1
            )
        finally:
            release_owner.set()
            if not task.done():
                await asyncio.wait_for(asyncio.shield(task), 5)

    json.load = observed_json_load
    builtins.open = observed_open
    doc_store.DocStore.load_index = observed_load_index
    threading.Event.wait = observed_wait
    threads = []
    try:
        if case == "sharing":
            coordinator = threading.Thread(
                target=release_when_waiter_arrives, daemon=True,
                name="load-coordinator",
            )
            threads.append(coordinator)
            coordinator.start()
            asyncio.run(public_calls())
            coordinator.join(5)
        else:
            owner = threading.Thread(
                target=load, args=("owner", owner_done),
                name="cache-owner", daemon=True,
            )
            waiter = threading.Thread(
                target=load, args=("waiter", waiter_done),
                name="cache-waiter", daemon=True,
            )
            threads.extend([owner, waiter])
            owner.start()
            synchronization["owner"] = owner_decoded.wait(5)
            waiter.start()
            synchronization["waiter"] = waiter_ready.wait(5)
            if case == "generation":
                previous_mtime = target.stat().st_mtime_ns
                save("# Updated\n\nA newly published generation.\n")
                published = target.stat()
                os.utime(target, ns=(
                    published.st_atime_ns,
                    max(published.st_mtime_ns, previous_mtime + 2_000_000_000),
                ))
                assert target.stat().st_mtime_ns > previous_mtime
            release_waiter.set()
            release_owner.set()
            owner.join(5)
            waiter.join(5)
    finally:
        release_waiter.set()
        release_owner.set()
        json.load = real_json_load
        builtins.open = real_open
        doc_store.DocStore.load_index = real_load_index
        threading.Event.wait = real_wait
    print(json.dumps({
        "case": case, "synchronization": synchronization,
        "decodes": decodes, "loaded": loaded, "returns": returns,
        "errors": errors, "owner_done": owner_done.is_set(),
        "waiter_done": waiter_done.is_set(),
    }))


class TestConcurrentIndexLoads:
    def test_public_cold_calls_share_one_complete_index(self, tmp_path):
        observed = _run_index_load_observation("sharing", tmp_path)
        assert observed["errors"] == []
        assert all(observed["synchronization"].values()), observed
        assert observed["returns"]["public_success"], observed
        identities = {r["identity"] for r in observed["loaded"]}
        assert (len(observed["decodes"]), len(identities)) == (1, 1), observed

    def test_waiter_settles_when_version_is_rejected(self, tmp_path):
        observed = _run_index_load_observation("rejection", tmp_path)
        assert all(observed["synchronization"].values()), observed
        assert observed["errors"] == []
        assert observed["decodes"], observed
        assert (
            observed["owner_done"], observed["waiter_done"],
            observed["returns"].get("owner"), observed["returns"].get("waiter"),
        ) == (True, True, True, True), observed

    def test_waiter_reads_generation_published_while_it_waits(self, tmp_path):
        observed = _run_index_load_observation("generation", tmp_path)
        assert all(observed["synchronization"].values()), observed
        assert observed["errors"] == []
        assert observed["owner_done"] and observed["waiter_done"], observed
        waiter = [r for r in observed["loaded"] if r["role"] == "waiter"][-1]
        assert "Updated" in waiter["titles"], observed
        assert "Original" not in waiter["titles"], observed
