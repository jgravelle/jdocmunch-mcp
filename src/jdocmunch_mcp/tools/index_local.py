"""Index local folder tool — walk, parse, summarize, save."""

import hashlib
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import pathspec

from ..parser import parse_file, preprocess_content, ALL_EXTENSIONS
from ..parser.sections import duplicate_anchor_fields
from ..parser.office import (
    OFFICE_EXTENSIONS,
    OFFICE_MAX_FILE_SIZE,
    office_available,
    convert_office,
    office_cache_dir,
    has_readable_text,
    no_text_warning,
    NO_TEXT_REASON,
)
from ..retrieval.roles import annotate_sections as _annotate_roles
from ..retrieval.glossary import extract_glossary, write_terms
from ..security import (
    validate_path,
    is_symlink_escape,
    is_secret_file,
    resolve_max_file_size,
    MAX_FILE_SIZE_ENV,
)
from ..storage import DocStore
from ..storage.doc_store import (
    INDEX_OWNED_SIDECAR_SUFFIXES,
    normalize_commit_sha,
    reserved_index_name_suffix,
)
from ..summarizer import summarize_sections
from ..embeddings import get_provider_name, should_embed
from ..embeddings.provider import prepare_embeddings
from ._embedding_coverage import attach_embedding_coverage as _attach_embedding_coverage
from ._embedding_coverage import attach_provider_failure as _attach_provider_failure
from ._git import local_git_head, local_git_paths_dirty, local_git_paths_tracked, stable_local_git_state
from ._constants import SKIP_PATTERNS, is_skipped_dot_dir


# A call that runs longer than this gets a warning naming the CLI command.
# MCP clients time a tool call out, and a folder of tens of thousands of files
# can take minutes to index. The CLI runs the same code with no such limit and
# writes to the same store root, so the MCP server reads its index afterwards.
LONG_RUN_HINT_SECONDS = 30


def _cli_command(folder_path: Path, name: Optional[str]) -> str:
    """The shell command that indexes ``folder_path`` with no MCP timeout."""
    cmd = f'jdocmunch-mcp index-local --path "{folder_path}"'
    if name:
        cmd += f' --name "{name}"'
    return cmd


def _cap_hit_cli_hint(folder_path: Path, name: Optional[str], discovered: int) -> str:
    return (
        " If a larger max_files makes this call time out, run "
        f"`{_cli_command(folder_path, name)} --max-files {discovered}` from a "
        "shell instead; the CLI has no MCP timeout."
    )


def _append_long_run_hint(
    warnings: list, latency_ms: int, folder_path: Path, name: Optional[str]
) -> None:
    """Point a slow call at the CLI before the next one times out."""
    if latency_ms / 1000 > LONG_RUN_HINT_SECONDS:
        warnings.append(
            f"This call took {latency_ms / 1000:.0f} s. An MCP client may time "
            "out on a larger folder. For very large folders, run "
            f"`{_cli_command(folder_path, name)}` from a shell; the MCP server "
            "uses the index it writes."
        )


def _default_local_name(folder_name: str, folder_path: Optional[str] = None) -> str:
    """Derive a storage-safe local index name from a folder basename (jdoc#72).

    Zero-config rule: if the basename is already a valid storage component,
    preserve it exactly (backward compatible). Otherwise slugify it to the
    allowed ``[A-Za-z0-9._-]`` charset and append a short hash of the folder's
    absolute path, so a label like ``"My Docs"`` becomes ``"my-docs-<hash>"``
    instead of failing storage validation downstream, and two
    differently-located folders that slugify to the same base don't silently
    collide.
    """
    if folder_name not in {".", ".."} and re.fullmatch(r"[A-Za-z0-9._-]+", folder_name):
        return folder_name
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", folder_name)
    slug = re.sub(r"-{2,}", "-", slug).strip("-.").lower()
    if not slug:
        slug = "local-docs"
    seed = folder_path if folder_path is not None else folder_name
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def normalize_local_index_name(
    name: Optional[str], folder_name: str, folder_path: Optional[str] = None
) -> str:
    """Resolve the caller-supplied ``name`` to a bare local storage component.

    Local doc indexes are stored under owner ``local`` and surfaced by
    ``doc_list_repos`` as the durable handle ``local/<name>``. An agent that
    discovers a repo and reuses that handle as the refresh ``name`` previously
    hit ``Invalid name: 'local/<name>'`` because ``name`` is validated as a
    single storage component (jdoc#67). Accept and normalize the ``local/``
    round-trip while still rejecting other owner prefixes, nested slashes, and
    empty local names (the downstream ``_safe_repo_component`` check catches
    ``.``/``..``/illegal chars on the returned value).

    When ``name`` is omitted the default is derived from the folder basename
    via :func:`_default_local_name`, so a basename that isn't a valid storage
    component (e.g. one containing spaces) yields a deterministic safe handle
    instead of failing storage validation downstream (jdoc#72).
    """
    if not name:
        return _default_local_name(folder_name, folder_path)
    if name.startswith("local/"):
        _owner, _, local_name = name.partition("/")
        # Empty or further-nested local names are not a valid round trip
        # (e.g. "local/" or "local/a/b"); reject here for a clean error.
        if not local_name or "/" in local_name or "\\" in local_name:
            raise ValueError(f"Invalid name: {name!r}")
        return local_name
    if "/" in name or "\\" in name:
        raise ValueError(f"Invalid name: {name!r}")
    return name


def _reserved_name_error(repo_name: str, suffix: str, explicit: bool) -> str:
    """The refusal for a name that would collide with a sidecar (#196)."""
    origin = "" if explicit else " (derived from the folder name)"
    return (
        f"Invalid name: {repo_name!r}{origin} ends in {suffix!r}, which this "
        f"store reserves for index sidecar files. Pass a different name=."
    )


def _load_gitignore(folder_path: Path) -> Optional[pathspec.PathSpec]:
    gitignore_path = folder_path / ".gitignore"
    if gitignore_path.is_file():
        try:
            content = gitignore_path.read_text(encoding="utf-8", errors="replace")
            return pathspec.PathSpec.from_lines("gitignore", content.splitlines())
        except Exception:
            pass
    return None


def _add_commit_fields(result: dict, index) -> None:
    if not index:
        return
    if index.head_sha:
        result["head_sha"] = index.head_sha
    result["source_dirty"] = bool(index.source_dirty)
    result["sha_certified"] = bool(index.sha_certified)
    if index.repo_at_sha:
        result["repo_at_sha"] = index.repo_at_sha


def _attach_reconciliation_outcome(result, graduating, disclosure):
    """Attach the Part C graduation outcome to a refresh response: a `graduated`
    block when the provisional index was promoted this refresh, otherwise any
    ambiguous/diverged disclosure that kept it provisional (fail closed)."""
    from ._worktree_corpus import REASON_GRADUATED
    if graduating:
        result["reconciliation"] = {
            "state": "graduated",
            "reason_code": REASON_GRADUATED,
            "detail": (
                "Git lineage was verified on this refresh; the previously "
                "provisional index was graduated to an established index."
            ),
        }
    elif disclosure is not None:
        result["reconciliation"] = disclosure
    return result


def _leftover_artifacts(store, owner: str, name: str) -> list:
    """Names of index-owned files still present after a retirement.

    Visibility for jdoc#86 — a partially failed cleanup must never be silent.
    Best-effort: an unreadable path is skipped, never raised."""
    leftovers = []
    try:
        index_path = store._index_path(owner, name)
    except Exception:
        return leftovers
    candidates = [
        index_path,
        index_path.with_name(f"{index_path.stem}.summary.json"),
    ]
    for suffix in INDEX_OWNED_SIDECAR_SUFFIXES:
        if suffix == ".summary.json":
            continue  # already listed above, off index_path.stem
        candidates.append(index_path.with_name(f"{name}{suffix}"))
    try:
        candidates.append(store._content_dir(owner, name))
    except Exception:
        pass
    for p in candidates:
        try:
            if p.exists():
                leftovers.append(p.name)
        except OSError:
            pass
    return leftovers


def _execute_retirement(store, owner, repo_name, repo_id, target, family,
                        reverify):
    """jdoc#89 QA-06/QA-07 — the coordinated destructive step shared by all
    three retirement paths (legacy apply, supersession, exact-dedup).

    The ordering is the contract:

      1. Capture proof-time fingerprints for BOTH handles. A missing or
         unreadable fingerprint fails closed — ``None`` never authorizes.
      2. RELOAD both indexes and re-prove the decisive predicates
         (``reverify(sel, peer)``) on the reloaded state. Because the token
         was captured BEFORE this reload, any change the re-proof ran on is
         the state the token describes, and any change AFTER the reload is
         caught by the guard in step 4 — the proved state and the accepted
         token can no longer diverge (the QA-06 proof/capture gap).
      3. Publish the durable retiring record and REQUIRE the receipt:
         cleanup never starts without authoritative recovery state on disk
         (QA-07).
      4. Guarded delete: ``delete_index`` re-verifies the exact publication
         and fingerprints after nonblocking retained-handle coordination,
         then holds those authorities through primary removal and conditional
         completion.

    Returns ``(outcome, info)``. Outcomes: ``"retired"``; ``"conflict"``
    (an index changed or vanished — ``info`` may carry ``changed_handles``);
    ``"unproven"`` (the reloaded state no longer satisfies the proof);
    ``"record_unavailable"`` (record publication failed; nothing destructive
    was attempted); ``"cleanup_incomplete"`` (the primary commit did not
    occur, so the retiring handle remains loadable). After the primary unlink,
    the outcome is always ``"retired"``; ``info`` additively discloses durable
    record cleanup state when publication completion needs recovery."""
    from ..storage.doc_store import RetirementConflict
    from ..storage.retirements import (
        begin_retirement,
        finish_retirement,
        pending_retirement,
    )

    t_owner, _, t_name = target.partition("/")
    fingerprints = {
        repo_id: store.index_fingerprint(owner, repo_name),
        target: store.index_fingerprint(t_owner, t_name),
    }
    missing = [h for h, fp in fingerprints.items() if not fp]
    if missing:
        return "conflict", {"changed_handles": missing}
    sel = store.load_index(owner, repo_name)
    peer = store.load_index(t_owner, t_name)
    if sel is None or peer is None:
        return "conflict", {"changed_handles": [
            h for h, idx in ((repo_id, sel), (target, peer)) if idx is None
        ]}
    if not reverify(sel, peer):
        return "unproven", {}
    publication_id = begin_retirement(
        store.base_path, owner, repo_name,
        retained=target, fingerprints=fingerprints, family=family,
    )
    if not publication_id:
        return "record_unavailable", {}
    delete_outcome = {}
    try:
        # jdoc#93 QA-23: this is the INTERNAL coordinated operation, already
        # mid-protocol with a published record on disk. A bounded wait for the
        # retiring handle's own lock is correct here — bailing out would leave
        # a pending record behind for a lock that clears in milliseconds. The
        # public delete path is the one that must never silently wait.
        removed = store.delete_index(
            owner, repo_name, expected_fingerprints=fingerprints,
            outcome=delete_outcome,
            lock_wait=True,
            retirement_publication=publication_id,
        )
    except RetirementConflict as conflict:
        cleanup_finished = finish_retirement(
            store.base_path,
            owner,
            repo_name,
            publication_id=publication_id,
        )
        info = {"changed_handles": conflict.changed}
        if not cleanup_finished:
            pending = pending_retirement(
                store.base_path, owner, repo_name
            )
            if pending is not None:
                info["pending_retirement"] = True
        return "conflict", info
    except Exception:
        removed = bool(delete_outcome.get("_primary_unlink_committed"))
    cleanup_info = {
        key: value
        for key, value in delete_outcome.items()
        if not key.startswith("_") and key != "reason_code"
    }
    if not removed:
        info = {}
        if pending_retirement(store.base_path, owner, repo_name) is not None:
            info["pending_retirement"] = True
        return "cleanup_incomplete", info
    return "retired", cleanup_info


def _resolve_legacy_reconcile(
    store, owner, repo_name, repo_id, folder_path,
    wt_evidence, call_selection, mode, t0,
):
    """jdoc#87 Part C.2 — prove (and under ``apply``, retire) a genuine
    pre-1.102 fieldless legacy index against its modern peer. Runs AFTER the
    ordinary full refresh has backfilled identity/certification on the
    selected handle. Returns ``(block, replacement)``:

      ``block``       -> attach as ``result["legacy_reconciliation"]``.
      ``replacement`` -> a complete response to return instead (the apply
                         retirement path, which returns the peer's handle).

    Safety contract (maintainer decisions on #87): the explicitly selected
    legacy handle is the ONLY possible loser; retirement requires exactly one
    non-provisional modern peer with matching lineage + relative root +
    durable selection, the same clean certified SHA on both sides, and every
    selected-handle path present in the peer with the same stored hash
    (missing = unproven, fail closed). ``report`` changes neither handle;
    ``apply`` repeats proof immediately before the only destructive step and
    never touches the peer. Basename disclosure is not authority (LC2-02)."""
    from ._worktree_corpus import (
        classify_graduation,
        filter_lineage_candidates,
        REASON_LEGACY_AMBIGUOUS,
        REASON_LEGACY_CLEANUP_INCOMPLETE,
        REASON_LEGACY_CONFLICT,
        REASON_LEGACY_CONTENT_DIFFERS,
        REASON_LEGACY_NO_MODERN_PEER,
        REASON_LEGACY_READY,
        REASON_LEGACY_RECONCILED,
        REASON_LEGACY_UNCERTIFIED,
    )

    def _kept(reason_code, detail, **extra):
        block = {"state": "kept", "reason_code": reason_code, "detail": detail}
        block.update(extra)
        return block, None

    sel_index = store.load_index(owner, repo_name)
    if sel_index is None:
        return _kept(
            REASON_LEGACY_CONFLICT,
            "The selected handle vanished between refresh and proof. "
            "Nothing was removed; re-run to retry.",
        )

    peers = filter_lineage_candidates(
        store.list_repos(), wt_evidence, allow_containment=False
    )
    peers = [c for c in peers if c.get("repo") != repo_id]
    action, target = classify_graduation(peers, call_selection)
    if action == "graduate":
        return _kept(
            REASON_LEGACY_NO_MODERN_PEER,
            "No non-provisional modern peer matches this corpus identity "
            "(lineage + relative root + durable selection). The legacy index "
            "was refreshed and kept; nothing was removed. Re-run WITHOUT "
            "legacy_reconcile to backfill it into the identity system — it "
            "is the only index for this corpus.",
        )
    if action == "ambiguous":
        return _kept(
            REASON_LEGACY_AMBIGUOUS,
            "More than one non-provisional modern peer matches this corpus "
            "identity. Retirement requires exactly one; nothing was removed. "
            "Resolve the peer ambiguity first (delete_index the duplicates "
            "or reconcile them), then re-run.",
            peer_count=len(peers),
        )

    t_owner, _, t_name = target.partition("/")
    peer_index = store.load_index(t_owner, t_name)
    if peer_index is None:
        return _kept(
            REASON_LEGACY_CONFLICT,
            "The modern peer vanished between classification and proof. "
            "Nothing was removed; re-run to retry.",
            established_handle=target,
        )

    s_sha = getattr(sel_index, "head_sha", None) or ""
    p_sha = getattr(peer_index, "head_sha", None) or ""
    certified = (
        bool(getattr(sel_index, "sha_certified", False))
        and not getattr(sel_index, "source_dirty", False)
        and bool(getattr(peer_index, "sha_certified", False))
        and not getattr(peer_index, "source_dirty", False)
        and s_sha and s_sha == p_sha
    )
    if not certified:
        return _kept(
            REASON_LEGACY_UNCERTIFIED,
            "Retirement requires BOTH indexes to represent the same clean "
            "certified commit. One side is dirty, uncertified, or at a "
            "different commit; nothing was removed. Commit/refresh both "
            "sides to the same clean state and re-run.",
            established_handle=target,
            selected_sha=s_sha or None,
            established_sha=p_sha or None,
        )

    s_docs = set(getattr(sel_index, "doc_paths", []) or [])
    s_hashes = getattr(sel_index, "file_hashes", {}) or {}
    p_hashes = getattr(peer_index, "file_hashes", {}) or {}
    differing = sorted(
        fp for fp in s_docs
        if not s_hashes.get(fp) or s_hashes.get(fp) != p_hashes.get(fp)
    )
    if differing:
        return _kept(
            REASON_LEGACY_CONTENT_DIFFERS,
            "Every selected-handle path must exist in the modern peer with "
            "the same stored hash; the listed files differ (or equality "
            "could not be proven from stored hashes). Not a duplicate — "
            "both indexes were kept, nothing removed.",
            established_handle=target,
            differing_files=differing[:20],
            differing_file_count=len(differing),
        )

    if mode == "report":
        return {
            "state": "report",
            "reason_code": REASON_LEGACY_READY,
            "established_handle": target,
            "would_remove_handle": repo_id,
            "covered_file_count": len(s_docs),
            "certified_sha": s_sha,
            "detail": (
                "Proof passed: exactly one modern peer, same clean certified "
                "commit, full path-and-hash coverage. Nothing was changed. "
                "Re-run with legacy_reconcile='apply' to retire this legacy "
                "handle and keep the peer."
            ),
        }, None

    # apply: repeat proof immediately before the only destructive step
    # (jdoc#86 final-recheck primitive — target identity, candidate set, and
    # peer generation must all be unchanged).
    peers2 = filter_lineage_candidates(
        store.list_repos(), wt_evidence, allow_containment=False
    )
    peers2 = [c for c in peers2 if c.get("repo") != repo_id]
    action2, target2 = classify_graduation(peers2, call_selection)
    fresh_peer = (
        store.load_index(t_owner, t_name)
        if action2 == "reconcile" and target2 == target
        else None
    )
    if (
        fresh_peer is None
        or (getattr(fresh_peer, "head_sha", None) or "") != p_sha
    ):
        return _kept(
            REASON_LEGACY_CONFLICT,
            "The modern peer or the candidate set changed between proof and "
            "retirement. Nothing was removed; re-run to retry against the "
            "current state.",
            established_handle=target,
        )
    # jdoc#88 QA-01 / jdoc#89 QA-06/QA-07: the recheck above and the physical
    # removal are not one moment. _execute_retirement captures fingerprints
    # for BOTH handles FIRST, re-proves certification + hash coverage on a
    # reload the token covers, requires the durable-record receipt, then runs
    # the guarded delete (verified again inside the deletion boundary and at
    # the pre-removal recheck).
    def _reverify(sel2, peer2):
        s2 = getattr(sel2, "head_sha", None) or ""
        p2 = getattr(peer2, "head_sha", None) or ""
        if not (
            bool(getattr(sel2, "sha_certified", False))
            and not getattr(sel2, "source_dirty", False)
            and bool(getattr(peer2, "sha_certified", False))
            and not getattr(peer2, "source_dirty", False)
            and s2 and s2 == p2
        ):
            return False
        s2_hashes = getattr(sel2, "file_hashes", {}) or {}
        p2_hashes = getattr(peer2, "file_hashes", {}) or {}
        return all(
            s2_hashes.get(fp) and s2_hashes.get(fp) == p2_hashes.get(fp)
            for fp in (getattr(sel2, "doc_paths", []) or [])
        )

    outcome, info = _execute_retirement(
        store, owner, repo_name, repo_id, target,
        family="legacy_reconcile", reverify=_reverify,
    )
    if outcome in ("conflict", "unproven"):
        return _kept(
            REASON_LEGACY_CONFLICT,
            "An index changed between proof and removal. The retirement was "
            "voided before the legacy index record was removed; both indexes "
            "remain loadable. Re-run to retry against the current state.",
            established_handle=target,
            **info,
        )
    if outcome == "record_unavailable":
        return _kept(
            REASON_LEGACY_CLEANUP_INCOMPLETE,
            "Retirement was proven, but the durable retirement record could "
            "not be published, so the destructive step was never started. "
            "Nothing was removed; fix the store's .retirements path and "
            "re-run with legacy_reconcile='apply' to retry.",
            established_handle=target,
        )
    if outcome == "cleanup_incomplete":
        return _kept(
            REASON_LEGACY_CLEANUP_INCOMPLETE,
            "Retirement was proven but removing the legacy index did not "
            "complete. It remains discoverable; re-run with "
            "legacy_reconcile='apply' to retry (idempotent).",
            established_handle=target,
            **info,
        )
    leftovers = _leftover_artifacts(store, owner, repo_name)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    replacement = {
        "success": True,
        "repo": target,
        "reused_established_handle": True,
        "requested_path": str(folder_path),
        "legacy_reconciliation": {
            "state": "reconciled",
            "reason_code": REASON_LEGACY_RECONCILED,
            "established_handle": target,
            "removed_handle": repo_id,
            "removed_file_count": len(s_docs),
            "certified_sha": s_sha,
            **info,
            "detail": (
                "The selected legacy index was proven an exact duplicate of "
                "its modern peer (verified identity, same clean certified "
                "commit, full path-and-hash coverage) and retired. The peer "
                "is unchanged and its handle is returned."
            ),
        },
        "_meta": {"latency_ms": latency_ms},
    }
    if leftovers:
        replacement["legacy_reconciliation"]["cleanup_incomplete"] = True
        replacement["legacy_reconciliation"]["leftover_files"] = leftovers[:10]
    return None, replacement


def _report_legacy_reconcile(
    store, owner, repo_name, repo_id, folder_path,
    wt_evidence, call_selection, sel_index, t0,
):
    """jdoc#88 QA-03 — ``legacy_reconcile="report"``, actually read-only.

    The shipped report ran the full refresh first, rewriting the legacy index
    whenever source files changed — precisely when the read-only guarantee
    mattered. This resolver proves from STORED snapshots plus live Git
    evidence and never enters a save path.

    Certification transitivity replaces the refresh: the stored loser and the
    stored peer must both be certified clean at one SHA, and the live checkout
    must be clean at that same SHA. Three clean legs at one commit mean the
    stored snapshots describe the live tree, so the stored path-and-hash
    comparison is the same proof apply would reach after its refresh. A
    genuinely uncertified legacy index reports honestly that report cannot
    certify it without writing; apply (which refreshes under C.2 intent)
    remains the certify-and-retire path."""
    from ._worktree_corpus import (
        classify_graduation,
        filter_lineage_candidates,
        REASON_LEGACY_AMBIGUOUS,
        REASON_LEGACY_CONFLICT,
        REASON_LEGACY_CONTENT_DIFFERS,
        REASON_LEGACY_NO_MODERN_PEER,
        REASON_LEGACY_READY,
        REASON_LEGACY_UNCERTIFIED,
    )

    def _respond(block):
        return {
            "success": True,
            "repo": repo_id,
            "requested_path": str(folder_path),
            "legacy_reconciliation": block,
            "_meta": {
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "read_only": True,
            },
        }

    def _kept(reason_code, detail, **extra):
        block = {"state": "kept", "reason_code": reason_code, "detail": detail}
        block.update(extra)
        return _respond(block)

    peers = filter_lineage_candidates(
        store.list_repos(), wt_evidence, allow_containment=False
    )
    peers = [c for c in peers if c.get("repo") != repo_id]
    action, target = classify_graduation(peers, call_selection)
    if action == "graduate":
        return _kept(
            REASON_LEGACY_NO_MODERN_PEER,
            "No non-provisional modern peer matches this corpus identity "
            "(lineage + relative root + durable selection). Nothing was "
            "changed. Re-run WITHOUT legacy_reconcile to backfill this "
            "index into the identity system — it is the only index for "
            "this corpus.",
        )
    if action == "ambiguous":
        return _kept(
            REASON_LEGACY_AMBIGUOUS,
            "More than one non-provisional modern peer matches this corpus "
            "identity. Retirement requires exactly one; nothing was changed. "
            "Resolve the peer ambiguity first, then re-run.",
            peer_count=len(peers),
        )

    t_owner, _, t_name = target.partition("/")
    peer_index = store.load_index(t_owner, t_name)
    if peer_index is None:
        return _kept(
            REASON_LEGACY_CONFLICT,
            "The modern peer vanished between classification and proof. "
            "Nothing was changed; re-run to retry.",
            established_handle=target,
        )

    s_sha = getattr(sel_index, "head_sha", None) or ""
    p_sha = getattr(peer_index, "head_sha", None) or ""
    live_sha = getattr(wt_evidence, "head_sha", None) or ""
    certified = (
        bool(getattr(sel_index, "sha_certified", False))
        and not getattr(sel_index, "source_dirty", False)
        and bool(getattr(peer_index, "sha_certified", False))
        and not getattr(peer_index, "source_dirty", False)
        and s_sha and s_sha == p_sha
        and not getattr(wt_evidence, "corpus_dirty", False)
        and live_sha == s_sha
    )
    if not certified:
        return _kept(
            REASON_LEGACY_UNCERTIFIED,
            "A read-only report requires BOTH stored indexes certified clean "
            "at one commit AND a clean checkout at that same commit — that "
            "is what lets stored snapshots stand in for a refresh. One leg "
            "failed (dirty, uncertified, or a different commit); nothing was "
            "changed. Commit/refresh to a clean shared state and re-run, or "
            "use legacy_reconcile='apply', which refreshes before proving.",
            established_handle=target,
            selected_sha=s_sha or None,
            established_sha=p_sha or None,
            checkout_sha=live_sha or None,
        )

    s_docs = set(getattr(sel_index, "doc_paths", []) or [])
    s_hashes = getattr(sel_index, "file_hashes", {}) or {}
    p_hashes = getattr(peer_index, "file_hashes", {}) or {}
    differing = sorted(
        fp for fp in s_docs
        if not s_hashes.get(fp) or s_hashes.get(fp) != p_hashes.get(fp)
    )
    if differing:
        return _kept(
            REASON_LEGACY_CONTENT_DIFFERS,
            "Every selected-handle path must exist in the modern peer with "
            "the same stored hash; the listed files differ (or equality "
            "could not be proven from stored hashes). Not a duplicate — "
            "nothing was changed.",
            established_handle=target,
            differing_files=differing[:20],
            differing_file_count=len(differing),
        )

    return _respond({
        "state": "report",
        "reason_code": REASON_LEGACY_READY,
        "established_handle": target,
        "would_remove_handle": repo_id,
        "covered_file_count": len(s_docs),
        "certified_sha": s_sha,
        "detail": (
            "Proof passed from stored snapshots and live Git evidence: "
            "exactly one modern peer, both indexes certified clean at this "
            "checkout's commit, full path-and-hash coverage. Nothing was "
            "changed — report performs no writes. Re-run with "
            "legacy_reconcile='apply' to retire this legacy handle and keep "
            "the peer."
        ),
    })


def _finish_legacy_reconcile(result, legacy_ctx):
    """Run the C.2 resolver at a successful-refresh return site (jdoc#87).

    ``legacy_ctx`` is None on ordinary calls (byte-identical behavior) or the
    kwargs dict for ``_resolve_legacy_reconcile``. Attaches the outcome block,
    or returns the apply-retirement replacement response."""
    if not legacy_ctx:
        return result
    block, replacement = _resolve_legacy_reconcile(**legacy_ctx)
    if replacement is not None:
        return replacement
    result["legacy_reconciliation"] = block
    return result


def _resolve_graduation(
    store, owner, repo_name, repo_id, folder_path, provisional_index,
    wt_evidence, call_selection, t0,
):
    """jdoc#80 Part C — decide the fate of a provisional index now that Git
    lineage is CONFIRMED (§4.2). Returns a dict:

      {"graduate": bool, "return": <response dict|None>, "disclosure": <dict|None>}

    ``graduate`` True means promote in place (the caller clears the provisional
    flag on the refresh save). ``return`` is a ready response that must be
    returned immediately (the reconcile auto-cleanup path). ``disclosure`` is a
    block to attach to the eventual refresh response (ambiguous / diverged —
    stays provisional, fails closed).

    Side-effect-free EXCEPT the reconcile auto-cleanup, which deletes ONLY the
    provisional index (the loser). An established index is never touched (I5).
    The whole decision is gated on confirmed lineage — the same proof #83
    requires, never weaker, never an accumulation of signals (I1)."""
    from ._worktree_corpus import (
        classify_graduation,
        filter_lineage_candidates,
        RECONCILIATION_PROVISIONAL,
        REASON_RECONCILED,
        REASON_GRADUATION_AMBIGUOUS,
        REASON_GRADUATION_DIVERGED,
        REASON_GRADUATION_CONTENT_DIFFERS,
    )
    from ._worktree_corpus import (
        REASON_GRADUATION_CLEANUP_INCOMPLETE,
        REASON_PROVISIONAL_NEWER,
        REASON_SUPERSEDED,
        REASON_SUPERSESSION_CLEANUP_INCOMPLETE,
        REASON_SUPERSESSION_CONFLICT,
    )
    from ._git import (
        ANCESTRY_ANCESTOR,
        ANCESTRY_DESCENDANT,
        commit_ancestry,
    )

    est = filter_lineage_candidates(
        store.list_repos(), wt_evidence, allow_containment=False
    )
    est = [c for c in est if c.get("repo") != repo_id]
    action, target = classify_graduation(est, call_selection)

    if action == "graduate":
        return {"graduate": True, "return": None, "disclosure": None}
    if action == "ambiguous":
        return {
            "graduate": False, "return": None,
            "disclosure": {
                "state": RECONCILIATION_PROVISIONAL,
                "reason_code": REASON_GRADUATION_AMBIGUOUS,
                "detail": (
                    "Git lineage was verified, but more than one established "
                    "index matches this corpus identity. The index was kept "
                    "provisional (fail closed); resolve the ambiguity before it "
                    "can graduate."
                ),
            },
        }

    # reconcile: an established index for this identity exists (I5). The
    # provisional is the loser.
    t_owner, _, t_name = target.partition("/")
    target_index = store.load_index(t_owner, t_name) if target else None
    if target_index is None:
        # The target vanished between listing and now — graduate in place.
        return {"graduate": True, "return": None, "disclosure": None}

    p_docs = set(getattr(provisional_index, "doc_paths", []) or [])
    e_docs = set(getattr(target_index, "doc_paths", []) or [])
    if not (p_docs <= e_docs):
        # The provisional has documents the established index lacks. Deleting it
        # would lose content, so fail closed and stay provisional (never delete
        # on divergence — jjg's auto-cleanup is safe ONLY because the loser is
        # a recomputable subset of the winner).
        return {
            "graduate": False, "return": None,
            "disclosure": {
                "state": RECONCILIATION_PROVISIONAL,
                "reason_code": REASON_GRADUATION_DIVERGED,
                "established_handle": target,
                "detail": (
                    "Git lineage was verified and an established index for this "
                    "corpus exists, but the provisional index has documents not "
                    "present in it. It was kept provisional (no automatic "
                    "removal) to avoid document loss. Refresh the established "
                    "index from a checkout containing those documents, or "
                    "delete whichever index you no longer need."
                ),
            },
        }

    # jdoc#85 C1-01/C1-02: path coverage alone does not prove redundancy. The
    # second destructive-safety gate requires every provisional file to exist
    # in the established index with the SAME stored hash — a missing hash on
    # either side leaves equality unproven and fails closed. Dirty state needs
    # no special case here: equal hashes prove the snapshots identical
    # regardless of Git cleanliness, and unequal hashes are kept apart
    # (Git ancestry cannot order uncommitted content — C1-05).
    p_hashes = getattr(provisional_index, "file_hashes", {}) or {}
    e_hashes = getattr(target_index, "file_hashes", {}) or {}
    differing = sorted(
        fp for fp in p_docs
        if not p_hashes.get(fp) or p_hashes.get(fp) != e_hashes.get(fp)
    )
    if differing:
        # jdoc#86: before settling for content-differs, try modern
        # verified-snapshot supersession. Prerequisites (ALL required; any
        # miss falls through to content-differs, never destructive):
        # both snapshots certified-clean at valid distinct commits, and the
        # stored provisional snapshot is still exactly what this checkout has
        # (same HEAD, not dirty) — retiring a stale snapshot would discard
        # the caller's newer content intent.
        p_sha = getattr(provisional_index, "head_sha", None) or ""
        e_sha = getattr(target_index, "head_sha", None) or ""
        ancestry = None
        prereqs_ok = (
            bool(getattr(provisional_index, "sha_certified", False))
            and not getattr(provisional_index, "source_dirty", False)
            and bool(getattr(target_index, "sha_certified", False))
            and not getattr(target_index, "source_dirty", False)
            and p_sha and e_sha and p_sha != e_sha
            and not getattr(wt_evidence, "corpus_dirty", False)
            and (getattr(wt_evidence, "head_sha", None) or "") == p_sha
        )
        if prereqs_ok:
            ancestry = commit_ancestry(Path(folder_path), p_sha, e_sha)

        if ancestry == ANCESTRY_DESCENDANT:
            # MS-01: the provisional holds the NEWER snapshot. Never retire
            # or overwrite the established index; report the explicit
            # completion path (MS-03) instead.
            t_bare = target.partition("/")[2] or target
            return {
                "graduate": False, "return": None,
                "disclosure": {
                    "state": RECONCILIATION_PROVISIONAL,
                    "reason_code": REASON_PROVISIONAL_NEWER,
                    "established_handle": target,
                    "provisional_sha": p_sha,
                    "established_sha": e_sha,
                    "relationship": "established_is_strict_ancestor_of_provisional",
                    "differing_files": differing[:20],
                    "differing_file_count": len(differing),
                    "next_action": (
                        f"Refresh the established handle from this checkout "
                        f"(index_local with name='{t_bare}' and this path), "
                        f"then re-run this refresh — exact deduplication will "
                        f"then retire the provisional automatically."
                    ),
                    "detail": (
                        "Git proves this provisional snapshot is strictly newer "
                        "than the established index. The established index is "
                        "never replaced automatically; both were kept."
                    ),
                },
            }

        if ancestry == ANCESTRY_ANCESTOR:
            # MS-02: the provisional is a certified strict ancestor of the
            # established snapshot. Final recheck (identity, candidate set,
            # target generation) immediately before the only destructive step.
            est2 = filter_lineage_candidates(
                store.list_repos(), wt_evidence, allow_containment=False
            )
            est2 = [c for c in est2 if c.get("repo") != repo_id]
            action2, target2 = classify_graduation(est2, call_selection)
            fresh_target = (
                store.load_index(t_owner, t_name)
                if action2 == "reconcile" and target2 == target
                else None
            )
            if (
                fresh_target is None
                or (getattr(fresh_target, "head_sha", None) or "") != e_sha
            ):
                return {
                    "graduate": False, "return": None,
                    "disclosure": {
                        "state": RECONCILIATION_PROVISIONAL,
                        "reason_code": REASON_SUPERSESSION_CONFLICT,
                        "established_handle": target,
                        "detail": (
                            "The established target or the candidate set "
                            "changed between classification and retirement. "
                            "Nothing was removed; re-run to retry against the "
                            "current state."
                        ),
                    },
                }
            # jdoc#88 QA-01 / jdoc#89 QA-06/QA-07: coordinated destructive
            # step — fingerprints captured first, ancestry closure re-proved
            # on a reload the token covers (both snapshots still certified
            # clean at the exact SHAs the ancestry proof ordered), durable
            # record receipt required, then the guarded delete.
            def _reverify(sel2, peer2):
                return (
                    bool(getattr(sel2, "sha_certified", False))
                    and not getattr(sel2, "source_dirty", False)
                    and (getattr(sel2, "head_sha", None) or "") == p_sha
                    and bool(getattr(peer2, "sha_certified", False))
                    and not getattr(peer2, "source_dirty", False)
                    and (getattr(peer2, "head_sha", None) or "") == e_sha
                )

            outcome, info = _execute_retirement(
                store, owner, repo_name, repo_id, target,
                family="supersession", reverify=_reverify,
            )
            if outcome in ("conflict", "unproven"):
                return {
                    "graduate": False, "return": None,
                    "disclosure": {
                        "state": RECONCILIATION_PROVISIONAL,
                        "reason_code": REASON_SUPERSESSION_CONFLICT,
                        "established_handle": target,
                        **info,
                        "detail": (
                            "An index changed between proof and removal. The "
                            "retirement was voided before the provisional "
                            "index record was removed; both indexes remain "
                            "loadable. Re-run to retry against the current "
                            "state."
                        ),
                    },
                }
            if outcome == "record_unavailable":
                return {
                    "graduate": False, "return": None,
                    "disclosure": {
                        "state": RECONCILIATION_PROVISIONAL,
                        "reason_code": REASON_SUPERSESSION_CLEANUP_INCOMPLETE,
                        "established_handle": target,
                        "detail": (
                            "Supersession was proven, but the durable "
                            "retirement record could not be published, so the "
                            "destructive step was never started. Nothing was "
                            "removed; fix the store's .retirements path and "
                            "re-run to retry."
                        ),
                    },
                }
            if outcome == "cleanup_incomplete":
                return {
                    "graduate": False, "return": None,
                    "disclosure": {
                        "state": RECONCILIATION_PROVISIONAL,
                        "reason_code": REASON_SUPERSESSION_CLEANUP_INCOMPLETE,
                        "established_handle": target,
                        **info,
                        "detail": (
                            "Supersession was proven but retiring the "
                            "provisional index did not complete. It remains "
                            "discoverable; re-run to retry (idempotent)."
                        ),
                    },
                }
            leftovers = _leftover_artifacts(store, owner, repo_name)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            response = {
                "success": True,
                "repo": target,
                "reused_established_handle": True,
                "requested_path": str(folder_path),
                "reconciliation": {
                    "state": "superseded",
                    "reason_code": REASON_SUPERSEDED,
                    "established_handle": target,
                    "removed_handle": f"{owner}/{repo_name}",
                    "removed_file_count": len(p_docs),
                    "provisional_sha": p_sha,
                    "established_sha": e_sha,
                    "relationship": "provisional_is_strict_ancestor_of_established",
                    **info,
                    "detail": (
                        "Git proved the provisional snapshot is a strict "
                        "ancestor of the established index's snapshot (same "
                        "verified corpus identity, both certified clean). The "
                        "older provisional was retired; the established index "
                        "is unchanged and its handle is returned."
                    ),
                },
                "_meta": {"latency_ms": latency_ms},
            }
            if leftovers:
                response["reconciliation"]["cleanup_incomplete"] = True
                response["reconciliation"]["leftover_files"] = leftovers[:10]
            return {"graduate": False, "return": response, "disclosure": None}

        disclosure = {
            "state": RECONCILIATION_PROVISIONAL,
            "reason_code": REASON_GRADUATION_CONTENT_DIFFERS,
            "established_handle": target,
            "differing_files": differing[:20],
            "differing_file_count": len(differing),
            "detail": (
                "Git lineage was verified and an established index for this "
                "corpus exists, but the provisional index holds different "
                "content for the files listed (or content equality could not "
                "be proven from stored hashes). This is not an exact "
                "duplicate, so both indexes were kept and nothing was "
                "removed. Review the differing files, or refresh whichever "
                "index is stale and re-run."
            ),
        }
        if ancestry is not None:
            # Probed but unordered/unproven — say so (jdoc#86 MS-04 reporting).
            disclosure["ancestry"] = ancestry
        return {"graduate": False, "return": None, "disclosure": disclosure}

    # Exact duplicate proven (identity gate + per-file hash equality) —
    # auto-cleanup the provisional (loser only), return the established handle.
    # jdoc#88 QA-02: the delete result is authoritative. If removal did not
    # complete, the reconcile did NOT happen — never report `reconciled` or
    # emit `removed_handle` for a loser that still exists. Keep both indexes
    # discoverable and report the recoverable, retryable state (mirrors the
    # supersession/legacy cleanup-incomplete paths, which already check this).
    # jdoc#88 QA-01 / jdoc#89 QA-06/QA-07: coordinated destructive step —
    # fingerprints captured first, the exact-duplicate proof (path coverage +
    # per-file hash equality) re-run on a reload the token covers, durable
    # record receipt required, then the guarded delete (verified inside the
    # deletion boundary and at the pre-removal recheck).
    from ._worktree_corpus import REASON_GRADUATION_CONFLICT

    def _reverify(sel2, peer2):
        p2_docs = set(getattr(sel2, "doc_paths", []) or [])
        e2_docs = set(getattr(peer2, "doc_paths", []) or [])
        if not (p2_docs <= e2_docs):
            return False
        p2_hashes = getattr(sel2, "file_hashes", {}) or {}
        e2_hashes = getattr(peer2, "file_hashes", {}) or {}
        return all(
            p2_hashes.get(fp) and p2_hashes.get(fp) == e2_hashes.get(fp)
            for fp in p2_docs
        )

    outcome, info = _execute_retirement(
        store, owner, repo_name, repo_id, target,
        family="exact_dedup", reverify=_reverify,
    )
    if outcome in ("conflict", "unproven"):
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "graduate": False,
            "return": {
                "success": True,
                "repo": repo_id,
                "requested_path": str(folder_path),
                "reconciliation": {
                    "state": RECONCILIATION_PROVISIONAL,
                    "reason_code": REASON_GRADUATION_CONFLICT,
                    "established_handle": target,
                    **info,
                    "detail": (
                        "The provisional index was proven an exact duplicate, "
                        "but an index changed between proof and removal. The "
                        "retirement was voided before the provisional index "
                        "record was removed; both indexes remain loadable. "
                        "Re-run to retry against the current state."
                    ),
                },
                "_meta": {"latency_ms": latency_ms},
            },
            "disclosure": None,
        }
    if outcome == "record_unavailable":
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "graduate": False,
            "return": {
                "success": True,
                "repo": repo_id,
                "requested_path": str(folder_path),
                "reconciliation": {
                    "state": RECONCILIATION_PROVISIONAL,
                    "reason_code": REASON_GRADUATION_CLEANUP_INCOMPLETE,
                    "established_handle": target,
                    "detail": (
                        "The provisional index was proven an exact duplicate, "
                        "but the durable retirement record could not be "
                        "published, so the destructive step was never "
                        "started. Nothing was removed; fix the store's "
                        ".retirements path and re-run to retry."
                    ),
                },
                "_meta": {"latency_ms": latency_ms},
            },
            "disclosure": None,
        }
    if outcome == "cleanup_incomplete":
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "graduate": False,
            "return": {
                "success": True,
                "repo": repo_id,
                "requested_path": str(folder_path),
                "reconciliation": {
                    "state": RECONCILIATION_PROVISIONAL,
                    "reason_code": REASON_GRADUATION_CLEANUP_INCOMPLETE,
                    "established_handle": target,
                    **info,
                    "detail": (
                        "The provisional index was proven an exact duplicate "
                        "of its established peer, but removing it did not "
                        "complete. Nothing was reconciled: the provisional "
                        "remains discoverable and the peer is untouched. "
                        "Re-run to retry the retirement (idempotent)."
                    ),
                },
                "_meta": {"latency_ms": latency_ms},
            },
            "disclosure": None,
        }
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "graduate": False,
        "return": {
            "success": True,
            "repo": target,
            "reused_established_handle": True,
            "requested_path": str(folder_path),
            "reconciliation": {
                "state": "reconciled",
                "reason_code": REASON_RECONCILED,
                "established_handle": target,
                "removed_handle": f"{owner}/{repo_name}",
                "removed_file_count": len(p_docs),
                **info,
                "detail": (
                    "Git lineage was verified; an established index for this "
                    "corpus already exists and every provisional file matches "
                    "it by stored hash. The provisional index was reconciled "
                    "(removed) and the established handle is returned. No "
                    "documents were lost."
                ),
            },
            "_meta": {"latency_ms": latency_ms},
        },
        "disclosure": None,
    }


def _should_skip(rel_path: str) -> bool:
    normalized = "/" + rel_path.replace("\\", "/")
    for pat in SKIP_PATTERNS:
        if ("/" + pat) in normalized:
            return True
    return False


def _sidecar_view(sections: list, content_for=None) -> list:
    """Normalize sections to dicts carrying body text, for the sidecar builders.

    jdoc#117: all four sidecars are derived from section CONTENT, and the two
    call paths hand it over differently. The full path holds in-memory
    ``Section`` objects whose ``.content`` is populated; the incremental path
    holds persisted dicts, and ``Section.to_dict`` deliberately drops content to
    keep the monolith small. Passing those dicts straight through would build
    every sidecar from empty strings -- a silent wipe, worse than the staleness
    it is meant to fix -- so the incremental caller supplies ``content_for`` to
    re-read the body by byte range.

    ``embedding`` is carried through when present because the related-graph's
    semantic half reads it; the other three ignore it.
    """
    out: list = []
    for sec in sections:
        if isinstance(sec, dict):
            row = dict(sec)
            if not row.get("content") and content_for is not None:
                row["content"] = content_for(sec) or ""
        else:
            row = sec.to_dict()
            row["content"] = getattr(sec, "content", "") or ""
            emb = getattr(sec, "embedding", None)
            if emb:
                row["embedding"] = emb
        out.append(row)
    return out


def _write_sidecars(storage_path, owner: str, name: str, sections: list) -> dict:
    """Rebuild the four derived sidecars. Returns a per-sidecar skip report.

    jdoc#117: these used to live inline on the full-index path only, three of
    them behind a bare ``except Exception: pass``. Two consequences, both
    invisible: an incremental refresh never rebuilt them at all (so
    ``get_related_sections`` answered from whenever the last FULL index ran),
    and a genuine failure on the full path was indistinguishable from a clean
    result. #103 already made that argument for the near-duplicate sidecar; it
    applies to all four. Failures are reported, never raised -- a sidecar is
    enrichment and must not fail an otherwise-good index.
    """
    skipped: dict = {}

    # v1.19.0: glossary.
    try:
        write_terms(storage_path, owner, name, extract_glossary(sections))
    except Exception as e:
        skipped["glossary"] = {"reason": "error", "detail": str(e)[:200]}

    # v1.24.0: related-graph adjacency list.
    try:
        from ..retrieval.related_persist import write as _write_related
        _write_related(storage_path, owner, name, sections)
    except Exception as e:
        skipped["related"] = {"reason": "error", "detail": str(e)[:200]}

    # v1.24.0: boilerplate detector.
    try:
        from ..retrieval.boilerplate import write as _write_boilerplate
        _write_boilerplate(storage_path, owner, name, sections)
    except Exception as e:
        skipped["boilerplate"] = {"reason": "error", "detail": str(e)[:200]}

    # v1.34.0: section near-duplicate detector. jdoc#103: ceiling-guarded, and
    # a skip is REPORTED rather than looking like "no duplicates found".
    try:
        from ..retrieval.dedup import write as _write_dedup, last_skip_reason
        _write_dedup(storage_path, owner, name, sections)
        reason = last_skip_reason()
        if reason:
            skipped["dedup"] = reason
    except Exception as e:
        skipped["dedup"] = {"reason": "error", "detail": str(e)[:200]}

    return skipped


_DISCOVERY_HARD_CEILING_MULT = 20  # safety: stop counting at max_files * this


#: Skip reasons a CALLER can act on, so the response names the paths and not
#: just a tally. ⚠ Deliberately not every reason: `gitignored` and
#: `unsupported_extension` are ordinary and would be thousands of paths on a
#: real repo, which is how a disclosure becomes noise nobody reads.
_ACTIONABLE_SKIP_REASONS = frozenset({
    "oversize", "stat_error", "read_error", "walk_error", "office_extra_not_installed",
    # A scanned PDF with no text layer: the caller can OCR it elsewhere or
    # find a text copy, and coverage is not complete without it.
    "no_extractable_text",
    # [ocr] extra: a scanned PDF OCR could not finish in this call's budget,
    # or whose pages past the cap were not read.
    "ocr_budget_exhausted", "ocr_pages_capped",
})

#: Per-reason cap on recorded paths. The COUNT is always exact; this bounds
#: only the sample, and the response says when it was truncated.
_MAX_SKIPPED_PATHS_PER_REASON = 20


def _count_skip(
    skip_counts: Optional[dict],
    reason: str,
    rel_path: str = "",
    skip_paths: Optional[dict] = None,
) -> None:
    """Tally one discovery-time skip (v1.103.0 coverage contract).

    No-op when the caller didn't ask for counts, so every existing
    ``discover_doc_files`` call keeps its exact prior behavior.

    jdoc#130: also records the PATH for an actionable reason, because a caller
    told ``oversize: 1`` still cannot tell which file to go and look at.
    """
    if skip_counts is not None:
        skip_counts[reason] = skip_counts.get(reason, 0) + 1
    if (
        skip_paths is not None
        and rel_path
        and reason in _ACTIONABLE_SKIP_REASONS
    ):
        bucket = skip_paths.setdefault(reason, [])
        if len(bucket) < _MAX_SKIPPED_PATHS_PER_REASON:
            bucket.append(rel_path)


def _coverage_skips_block(
    skip_counts: Optional[dict], skip_paths: Optional[dict]
) -> dict:
    """The index response's half of the coverage contract (jdoc#130).

    ⚠⚠ These counts were already computed and already PERSISTED into the
    index's ``coverage.skip_counts``; the response carried none of them. A
    count computed and withheld at the one moment the caller could act on it
    is the same defect as not computing it -- jcodemunch-mcp's `churn_surface`
    and `dead_code_pct: 0.0` are the same shape.

    ⚠ ``truncated`` is NOT what disclosed this and must not be read as though
    it were: it refers only to the ``max_files`` cap, so a run that dropped a
    1.25 MB document answered ``truncated: false`` -- true, and the opposite of
    what the caller needed to know. This block is what makes the drop visible.
    """
    nonzero = {k: v for k, v in (skip_counts or {}).items() if v}
    actionable = {k: v for k, v in nonzero.items() if k in _ACTIONABLE_SKIP_REASONS}
    # ⚠⚠ `coverage_complete` is the field `truncated` was being misread as.
    # It is keyed on the ACTIONABLE reasons only: `gitignored` and
    # `unsupported_extension` fire on every ordinary repo (900 and 16 on the
    # corpus this was found against), so keying on all of them would make it
    # False always -- and a signal that always fires hides the case it exists
    # for, which is the guard-nobody-believes failure this repo has hit twice.
    block: dict = {"coverage_complete": not actionable}
    if not nonzero:
        return block
    block["skip_counts"] = nonzero
    paths = {k: list(v) for k, v in (skip_paths or {}).items() if v}
    if paths:
        block["skipped_paths"] = paths
        capped = sorted(
            k for k, v in paths.items()
            if nonzero.get(k, 0) > len(v)
        )
        if capped:
            # The COUNT is exact; say plainly that the sample is not.
            block["skipped_paths_truncated"] = capped
    if "oversize" in nonzero:
        block["oversize_note"] = (
            f"{nonzero['oversize']} file(s) exceeded the per-file size cap "
            f"({resolve_max_file_size():,} bytes) and are NOT in the index. "
            f"Raise it with {MAX_FILE_SIZE_ENV}."
        )
    return block


def _walk_rel(dir_rel: str, name: str = "") -> str:
    """Root-relative POSIX path for an os.walk entry, as gitignore matching sees it.

    ⚠⚠ This exists because `f"{dir_rel}/{name}".lstrip("./")` was WRONG, and
    wrong in a way that read as correct (jdoc#102, @faxik). ``str.lstrip`` takes
    a CHARACTER SET, not a prefix, so it eats the leading dot of the first path
    component along with the "./" it was meant to remove::

        "./.worktrees/".lstrip("./")            -> "worktrees/"     # pattern misses
        ".worktrees/a/copy.md".lstrip("./")     -> "worktrees/a/copy.md"

    Undotted directories were pruned correctly, which is exactly why this
    survived: only a gitignored directory whose name STARTS WITH A DOT leaked,
    and those are the common ones — `.venv/`, `.tox/`, `.next/`, `.cache/`,
    `.worktrees/`. The reporter's repo indexed 9,813 documents where ~3,100
    exist, roughly 48 copies of one corpus, because git worktrees lived under a
    gitignored `.worktrees/`.

    Duplicate copies are not merely a cost: near-identical sections from stale
    branches compete with the live one, so retrieval quality degrades too.

    Both the directory-pruning and the per-file check must use this, or files
    nested under a leaked dot-directory escape the fallback as well.
    """
    base = "" if dir_rel in ("", ".") else f"{dir_rel}/"
    return f"{base}{name}"


# jdoc#135: one implementation, shared with `index_repo`. The names are
# re-exported under their original spelling because existing tests and call
# sites reference them here.
from ._changes import CHANGES_CAP, build_changes_list, changes_fields  # noqa: F401

_build_changes_list = build_changes_list
_changes_fields = changes_fields


def _iso_mtimes(mtimes_by_relpath: dict, raw_files: dict) -> dict:
    """jdoc#136: {doc_path: naive-local ISO string} for the files being saved.

    ⚠ Scoped to `raw_files`, the documents this pass actually wrote. Passing the
    whole walk would record a time for a file the pass skipped, which reads as
    "indexed at" for something that was not.
    """
    out: dict = {}
    for dp in raw_files:
        mt = mtimes_by_relpath.get(dp)
        if mt is not None:
            out[dp] = datetime.fromtimestamp(mt).isoformat()
    return out


def discover_doc_files(
    folder_path: Path,
    max_files: int = 10_000,
    max_size: Optional[int] = None,
    extra_ignore_patterns: Optional[list] = None,
    follow_symlinks: bool = False,
    sort_by: str = "newest",
    skip_counts: Optional[dict] = None,
    include_dot_dirs: Optional[list] = None,
    skip_paths: Optional[dict] = None,
    secret_rel_prefix: str = "",
    count_ceiling: Optional[int] = None,
) -> tuple:
    """Discover doc files (.md, .txt, .rst) with security filtering.

    ``secret_rel_prefix`` (jdoc#216): POSIX path of ``folder_path`` relative to
    the index root, for a sub-walk over a directory listed in ``paths``. The
    secret check and its warning see ``<prefix>/<rel>``, the path the full walk
    would see, so a directory-scoped pattern such as ``.docker/config.json``
    still matches when the caller lists ``.docker``. Empty = this is the root.

    ``count_ceiling`` (jdoc#217): overrides the discovery safety ceiling
    (default ``max_files * _DISCOVERY_HARD_CEILING_MULT``). A sub-walk whose
    share of the cap is small, or zero, still counts its files against the
    whole call's ceiling, so the caller can report truncation.

    ``include_dot_dirs`` (jdoc#113): directory NAMES to index despite starting
    with a dot, unioned with ``DOT_DIR_ALLOWLIST`` (``.github``). Dotted
    directories are otherwise pruned by rule, so a tool that writes a dotfile
    cache into the corpus cannot have it ingested as documentation.

    ``skip_counts`` (v1.103.0): optional dict the walk tallies per-reason skip
    counts into (``unsupported_extension``, ``oversize``, ``gitignored``, ...)
    at the existing skip sites — the index-time half of the coverage contract
    an absent verdict discloses. Omitted = no counting, behavior unchanged.

    Returns ``(files, warnings, discovered_count, mtimes_by_path)``.
    ``mtimes_by_path`` maps each returned ``Path`` to its POSIX mtime float
    (raw, not formatted). ``files`` is capped at
    ``max_files``; ``discovered_count`` is the total that matched all filters
    (capped at ``max_files * _DISCOVERY_HARD_CEILING_MULT`` so a pathological
    directory tree cannot run forever). When ``discovered_count > max_files``
    the caller is responsible for surfacing truncation (jdoc#15).

    ``sort_by`` (jdoc#16) controls truncation order:
      * ``"newest"`` (default): when the cap is hit, the indexed subset is
        the ``max_files`` files with the most recent mtime. So a freshly-
        edited file is always in the index regardless of where it sits in
        the filesystem walk.
      * ``"walk_order"``: take the first ``max_files`` in filesystem-walk
        order (the pre-jdoc#16 behavior). Useful for deterministic
        reproducible builds where mtimes can shift.
    """
    # jdoc#130: resolve the cap HERE, not as a default argument. A default
    # binds `DEFAULT_MAX_FILE_SIZE` at import, so JDOCMUNCH_MAX_FILE_SIZE set
    # after this module loads would be read and ignored.
    if max_size is None:
        max_size = resolve_max_file_size()
    discovered_items: list = []  # [(file_path, mtime_or_zero), ...]
    warnings = []
    hard_ceiling = (
        max_files * _DISCOVERY_HARD_CEILING_MULT
        if count_ceiling is None else count_ceiling
    )
    root = folder_path.resolve()

    gitignore_spec = _load_gitignore(root)
    extra_spec = None
    if extra_ignore_patterns:
        try:
            extra_spec = pathspec.PathSpec.from_lines("gitignore", extra_ignore_patterns)
        except Exception:
            pass

    def on_walk_error(error):
        failed_path = Path(error.filename) if error.filename else root
        try:
            rel_path = failed_path.relative_to(root).as_posix()
        except ValueError:
            rel_path = str(failed_path)
        warnings.append(f"Failed to scan {failed_path}: {error}")
        _count_skip(skip_counts, "walk_error", rel_path, skip_paths)

    for dirpath, dirnames, filenames in os.walk(
        root, followlinks=follow_symlinks, onerror=on_walk_error,
    ):
        dir_path = Path(dirpath)
        try:
            dir_rel = dir_path.relative_to(root).as_posix()
        except ValueError:
            dirnames.clear()
            continue

        # Prune skipped directories in-place so os.walk won't descend into them.
        # ⚠ Build the relative path with _walk_rel, never `lstrip("./")` — see
        # its docstring (jdoc#102). Every ignore check below must see the SAME
        # string git would match, or an ignored directory is silently walked.
        kept_dirs = []
        for d in dirnames:
            # jdoc#113: dotted directories are pruned by RULE. Counted so the
            # exclusion is reportable — a walk that silently drops a subtree is
            # indistinguishable from a corpus that never had one.
            if is_skipped_dot_dir(d, include_dot_dirs):
                _count_skip(skip_counts, "dot_directory")
                continue
            walk_rel = _walk_rel(dir_rel, f"{d}/")
            if _should_skip(walk_rel):
                continue
            if gitignore_spec and gitignore_spec.match_file(walk_rel):
                continue
            if extra_spec and extra_spec.match_file(walk_rel):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for filename in filenames:
            # A file no parser reads is skipped BEFORE the filesystem checks.
            # Those checks (lstat, resolve) guard a READ, and this file is never
            # read. On a 128k-file tree with 107k such files they were most of
            # an 80 s walk. ⚠ Doc and office candidates still meet every check
            # below in the original order. Only a file that could never be
            # indexed changes attribution: a non-doc symlink, secret or
            # out-of-root file now counts as `unsupported_extension`, and none
            # of those reasons is in `_ACTIONABLE_SKIP_REASONS`.
            file_path = dir_path / filename
            ext = file_path.suffix.lower()
            if ext not in OFFICE_EXTENSIONS and ext not in ALL_EXTENSIONS:
                _count_skip(skip_counts, "unsupported_extension")
                continue

            # One lstat per file. Asking `is_symlink()` twice cost a second
            # stat on every file in the tree, doc or not.
            file_is_link = file_path.is_symlink()
            if not follow_symlinks and file_is_link:
                _count_skip(skip_counts, "symlink_not_followed")
                continue
            if file_is_link and is_symlink_escape(root, file_path):
                warnings.append(f"Skipped symlink escape: {file_path}")
                _count_skip(skip_counts, "symlink_escape")
                continue

            # `root` was resolved above; the file is still resolved per call.
            if not validate_path(root, file_path, root_is_resolved=True):
                warnings.append(f"Skipped path traversal: {file_path}")
                _count_skip(skip_counts, "path_traversal")
                continue

            rel_path = _walk_rel(dir_rel, filename)

            if _should_skip(rel_path):
                _count_skip(skip_counts, "skip_pattern")
                continue

            if gitignore_spec and gitignore_spec.match_file(rel_path):
                _count_skip(skip_counts, "gitignored")
                continue

            if extra_spec and extra_spec.match_file(rel_path):
                _count_skip(skip_counts, "extra_ignore_pattern")
                continue

            secret_rel = (
                f"{secret_rel_prefix}/{rel_path}" if secret_rel_prefix else rel_path
            )
            if is_secret_file(secret_rel):
                warnings.append(f"Skipped secret file: {secret_rel}")
                _count_skip(skip_counts, "secret_file")
                continue

            if ext in OFFICE_EXTENSIONS:
                if not office_available():
                    # pdf/docx/pptx/epub need the optional markitdown extra
                    # (pip install jdocmunch-mcp[office]); distinct skip
                    # reason so coverage reporting names the actual cause.
                    _count_skip(
                        skip_counts, "office_extra_not_installed",
                        rel_path, skip_paths,
                    )
                    continue
            elif ext not in ALL_EXTENSIONS:
                _count_skip(skip_counts, "unsupported_extension")
                continue

            try:
                st = file_path.stat()
                size_cap = OFFICE_MAX_FILE_SIZE if ext in OFFICE_EXTENSIONS else max_size
                if st.st_size > size_cap:
                    _count_skip(skip_counts, "oversize", rel_path, skip_paths)
                    continue
                mtime = st.st_mtime
            except OSError:
                _count_skip(skip_counts, "stat_error", rel_path, skip_paths)
                continue

            discovered_items.append((file_path, mtime))

        # Stop walking entirely when the safety ceiling is reached so an
        # adversarial / runaway directory tree can't churn forever.
        if len(discovered_items) >= hard_ceiling:
            break

    discovered = len(discovered_items)
    if sort_by == "newest" and discovered > max_files:
        # Only sort on the truncation path; the un-truncated case
        # preserves walk order so callers see no behavior change.
        discovered_items.sort(key=lambda item: item[1], reverse=True)
    kept = discovered_items[:max_files]
    files = [fp for fp, _ in kept]
    mtimes = {fp: mt for fp, mt in kept}
    return files, warnings, discovered, mtimes


def _resolve_explicit_paths(
    folder_path: Path,
    paths: list,
    max_files: int,
    follow_symlinks: bool,
    include_dot_dirs: Optional[list] = None,
) -> tuple:
    """Resolve a caller-supplied list of paths into the doc-file shape that the
    downstream pipeline expects. Each entry may be:

      * an absolute path under ``folder_path``, or
      * a path relative to ``folder_path``,
      * a directory (recursed via ``discover_doc_files`` against that subtree),
      * a file (validated and added when its extension is known).

    Returns ``(files, warnings, requested, mtimes_by_path, discovered)``.
    ``discovered`` (jdoc#217) is how many indexable files the listed entries
    hold, INCLUDING those past ``max_files``, so the caller can report
    truncation the way the folder walk does. Every entry is still visited
    after the cap fills; past it, entries are only counted. The count shares
    the walk's safety ceiling (``max_files * _DISCOVERY_HARD_CEILING_MULT``).
    ``requested`` is
    the list of root-relative POSIX paths for every entry that resolved
    inside ``folder_path`` — including entries that no longer exist on disk —
    so the caller can scope an incremental diff to exactly what was asked for
    (jdoc#31). ``mtimes_by_path`` maps each returned ``Path`` to its POSIX
    mtime float. Mirrors ``discover_doc_files`` semantics for security:
    rejects symlink escapes, path-traversal attempts, and entries outside
    ``folder_path``, and runs the secret check on the ROOT-relative path
    (jdoc#216): a listed file, and every file under a listed directory, is
    refused exactly when the walk would refuse it, with the walk's warning.
    Skips entries with unknown extensions silently (caller gets a `warnings`
    entry per skip).
    """
    files: list = []
    warnings: list = []
    requested: list = []
    seen: set = set()
    abs_mtimes: dict = {}
    hard_ceiling = max_files * _DISCOVERY_HARD_CEILING_MULT
    # Distinct indexable files the listed entries hold beyond what `files`
    # keeps (jdoc#217).
    overflow = 0

    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            warnings.append(f"Skipped empty/non-string path: {raw!r}")
            continue
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = (folder_path / p)
        try:
            p = p.resolve()
        except OSError as e:
            warnings.append(f"Skipped unresolvable path {raw!r}: {e}")
            continue

        try:
            rel = p.relative_to(folder_path).as_posix()
        except ValueError:
            warnings.append(f"Skipped path outside folder: {raw!r}")
            continue
        requested.append(rel)

        if not p.exists():
            warnings.append(f"Skipped non-existent path: {raw!r}")
            continue

        if p.is_dir():
            # ⚠ `p` is this sub-walk's ROOT, so naming a dotted directory in
            # `paths` still indexes it (an explicit request is not a stray
            # cache). Only dotted directories BELOW it are pruned.
            # jdoc#217: the sub-walk returns EVERY file it finds (up to the
            # call's ceiling) so files past the cap are counted, and counted
            # once when entries overlap. The kept subset is chosen as before:
            # when this entry holds more than the cap has room for, the newest
            # files win, exactly as the sub-walk's own truncation picked them.
            room = max(max_files - len(files), 0)
            ceiling_left = max(hard_ceiling - len(files) - overflow, 0)
            sub_files, sub_warnings, _sub_discovered, sub_mtimes = discover_doc_files(
                p,
                max_files=ceiling_left,
                follow_symlinks=follow_symlinks,
                include_dot_dirs=include_dot_dirs,
                secret_rel_prefix="" if rel == "." else rel,
                count_ceiling=ceiling_left,
            )
            warnings.extend(sub_warnings)
            if len(sub_files) > room:
                sub_files = sorted(
                    sub_files, key=lambda f: sub_mtimes.get(f, 0.0), reverse=True,
                )
            for i, f in enumerate(sub_files):
                fr = f.resolve()
                if fr in seen:
                    continue
                seen.add(fr)
                if i < room and len(files) < max_files:
                    files.append(f)
                    if f in sub_mtimes:
                        abs_mtimes[f] = sub_mtimes[f]
                else:
                    overflow += 1
        elif p.is_file():
            if not follow_symlinks and p.is_symlink():
                warnings.append(f"Skipped symlink (follow_symlinks=False): {raw!r}")
                continue
            if p.is_symlink() and is_symlink_escape(folder_path, p):
                warnings.append(f"Skipped symlink escape: {raw!r}")
                continue
            if not validate_path(folder_path, p):
                warnings.append(f"Skipped path traversal: {raw!r}")
                continue
            ext = p.suffix.lower()
            if ext in OFFICE_EXTENSIONS:
                if not office_available():
                    warnings.append(
                        f"Skipped office document (install "
                        f"jdocmunch-mcp[office]): {raw!r}"
                    )
                    continue
            elif ext not in ALL_EXTENSIONS:
                warnings.append(f"Skipped unsupported extension: {raw!r}")
                continue
            # jdoc#216: the walk's secret check, on the root-relative path and
            # with the walk's warning. An explicit path bypasses .gitignore by
            # design; it never bypasses this.
            if is_secret_file(rel):
                warnings.append(f"Skipped secret file: {rel}")
                continue
            pr = p.resolve()
            if pr not in seen:
                seen.add(pr)
                if len(files) < max_files:
                    files.append(p)
                    try:
                        abs_mtimes[p.resolve()] = p.stat().st_mtime
                    except OSError:
                        pass
                else:
                    overflow += 1
        else:
            warnings.append(f"Skipped non-file/non-dir entry: {raw!r}")

        if len(files) + overflow >= hard_ceiling:
            break

    return files, warnings, requested, abs_mtimes, len(files) + overflow


class _OcrState:
    """Per-call OCR bookkeeping for ``index_local`` (the ``[ocr]`` extra).

    Holds the two-key decision, the lazily detected engine, the shared time
    budget, the per-document results used to mark sections, and the
    response's ``ocr`` block.
    """

    def __init__(self, requested: bool, budget_seconds, max_pages, cache_dir):
        from ..parser import ocr as _ocr
        self._ocr = _ocr
        self.requested = bool(requested)
        self.config_on = _ocr.ocr_enabled_in_config()
        self.active = _ocr.ocr_active(self.requested)
        self.budget = _ocr.Budget(
            _ocr.DEFAULT_BUDGET_SECONDS if budget_seconds is None else budget_seconds
        )
        if max_pages is None or int(max_pages) < 0:
            self.max_pages = _ocr.DEFAULT_MAX_PAGES
        else:
            self.max_pages = int(max_pages)
        self.cache_dir = cache_dir
        self._engine = None
        self._engine_reason = None
        self.results: dict = {}
        self.capped: list = []
        self.deferred: list = []
        self._explained = False

    def wants(self, file_path, content: str) -> bool:
        if not self.active or not str(file_path).lower().endswith(".pdf"):
            return False
        if not has_readable_text(content):
            return True
        try:
            # Detect across the whole document; the cap limits OCR work,
            # not detection (#203).
            return self._ocr.pdf_has_textless_pages(file_path, 0)
        except Exception:
            return False

    def _get_engine(self):
        if self._engine is None and self._engine_reason is None:
            self._engine, self._engine_reason = self._ocr.detect_engine()
        return self._engine

    def read(self, file_path, rel_path: str, warnings: list):
        """``(text or None, skip_reason or None)``; None text means no engine."""
        engine = self._get_engine()
        if engine is None:
            return None, None
        res = self._ocr.ocr_pdf(file_path, engine, self.budget,
                                max_pages=self.max_pages, cache_dir=self.cache_dir)
        if not res.complete:
            self.deferred.append(rel_path)
            warnings.append(
                f"OCR for {rel_path} did not finish within this call's time budget. "
                "Pages read so far are cached and the next call continues. For large "
                "scanned folders run `jdocmunch-mcp index-local --ocr` from a shell, "
                "where there is no time budget."
            )
            return None, "ocr_budget_exhausted"
        if res.pages_capped:
            self.capped.append(rel_path)
            warnings.append(
                f"OCR read the first {self.max_pages} scanned pages of {rel_path}; "
                f"{res.pages_capped} more were not read (raise ocr_max_pages to include them)."
            )
        if res.ocr_pages:
            self.results[rel_path] = res
            warnings.append(
                f"OCR read {len(res.ocr_pages)} scanned page(s) of {rel_path} with "
                f"{res.engine}. OCR text may contain errors, and tables and forms may "
                "come out scrambled. Sections from it are marked text_source=ocr."
            )
        return res.text, None

    def explain_unread(self, warnings: list) -> None:
        """Why a scanned PDF stayed unread; said once per call."""
        if self._explained:
            return
        if self.requested and not self.config_on:
            warnings.append(
                "OCR was requested, but JDOCMUNCH_OCR is not set in config, so no OCR "
                "ran. Both keys are needed: JDOCMUNCH_OCR=1 in your MCP client's env, "
                "and ocr=true on the call (or --ocr on the CLI)."
            )
            self._explained = True
        elif self.active and self._engine is None and self._engine_reason:
            warnings.append(
                f"OCR is on, but {self._engine_reason}. jDocMunch never installs one."
            )
            self._explained = True

    def mark(self, rel_path: str, sections) -> None:
        res = self.results.get(rel_path)
        if res is not None and sections:
            self._ocr.mark_sections(sections, res)

    def attach(self, result: dict) -> None:
        """State in the response whether OCR was requested, enabled and used."""
        if not (self.requested or self.results):
            return
        block = {
            "requested": self.requested,
            "enabled_in_config": self.config_on,
            "used": bool(self.results),
            "pages": sum(len(r.ocr_pages) for r in self.results.values()),
            "documents": sorted(self.results)[:20],
            "documents_total": len(self.results),
        }
        if self._engine is not None:
            block["engine"] = self._engine.identity
        elif self._engine_reason and self.active:
            block["engine_unavailable"] = self._engine_reason
        if self.results:
            block["seconds"] = round(sum(r.seconds for r in self.results.values()), 2)
        if self.deferred:
            block["deferred_documents"] = sorted(self.deferred)[:20]
        result["ocr"] = block


def index_local(
    path: str,
    name: Optional[str] = None,
    use_ai_summaries: bool = True,
    use_embeddings="auto",
    storage_path: Optional[str] = None,
    extra_ignore_patterns: Optional[list] = None,
    include_dot_dirs: Optional[list] = None,
    follow_symlinks: bool = False,
    incremental: bool = True,
    max_files: int = 10_000,
    sort_by: str = "newest",
    autotune: bool = False,
    paths: Optional[list] = None,
    worktree_mode: str = "reuse_equivalent",
    legacy_reconcile: Optional[str] = None,
    ocr: Optional[bool] = None,
    ocr_budget_seconds: Optional[float] = None,
    ocr_max_pages: Optional[int] = None,
) -> dict:
    """Index a local folder containing documentation files.

    Args:
        path: Path to local folder.
        name: Optional repo identifier override. Use when two folders share the same
              name (e.g. two libraries both with a 'docs' folder). Defaults to the
              folder name.
        use_ai_summaries: Whether to use AI for section summaries.
        use_embeddings: True/False/"auto". "auto" (default) enables embeddings when
                        an embedding provider is configured (GOOGLE_API_KEY,
                        OPENAI_API_KEY, openai-compatible
                        + JDOCMUNCH_OPENAI_COMPAT_URL + JDOCMUNCH_OPENAI_COMPAT_MODEL,
                        or sentence-transformers installed).
        storage_path: Custom storage path (default: ~/.doc-index/).
        extra_ignore_patterns: Additional gitignore-style patterns to exclude.
        follow_symlinks: Whether to follow symlinks.
        incremental: When True and an existing index exists, only re-index changed files.
        max_files: Maximum number of doc files to index. Default 10000.
                   When hit, response includes truncated/discovered/indexed
                   top-level fields (jdoc#15).
        sort_by: "newest" (default) or "walk_order". Controls which subset
                 is indexed when discovered > max_files. "newest" sorts by
                 mtime descending so recently-edited files always make it
                 into the index regardless of filesystem-walk position
                 (jdoc#16). "walk_order" preserves the pre-1.65 behavior
                 for callers needing deterministic reproducible builds.
                 No effect when the corpus fits under the cap.
        paths: Optional list of explicit paths to index. When provided, the tree
            walk is skipped; only these files (and the contents of any directories
            in the list) are indexed. Each entry may be absolute or relative to
            ``path``. Useful for batch-indexing exactly the files an agent already
            knows about — e.g. the doc files git just touched.
            On an existing index with ``incremental=True`` the diff is scoped to
            the listed subset (jdoc#31): listed files are added/updated, a listed
            file that no longer exists on disk is removed, and indexed files NOT
            in the list are left untouched (never treated as deleted).
        worktree_mode: ``"reuse_equivalent"`` (default, jdoc#83) recognizes when
            an equivalent corpus in a linked Git worktree already has an
            established index — a proven-fresh equivalent is reused (returned,
            not refreshed) instead of creating a duplicate; stale, dirty,
            ambiguous, or evidence-incomplete outcomes return a bounded
            decision with no write. ``"branch_local"`` opts out: intentionally
            create or refresh an exact-path index for THIS worktree.
        legacy_reconcile: jdoc#87 (Part C.2). ``"report"`` proves whether the
            explicitly named pre-1.102 fieldless legacy index is an exact
            duplicate of its single modern peer (same verified identity, same
            clean certified commit, full path-and-hash coverage) WITHOUT
            changing anything; ``"apply"`` repeats the proof immediately
            before retiring the selected legacy handle (the only possible
            loser — the peer is never touched). Requires an explicit
            ``name=`` selecting a handle that is fieldless at call start, a
            full refresh (no ``paths``), default ``worktree_mode``, and
            confirmed Git lineage; anything else fails closed with
            ``legacy_reconcile_not_applicable`` and no write. Omitted
            (default): an ordinary refresh stays backfill-only and never
            retires anything.
        ocr: ``[ocr]`` extra (v1.149.0). True reads scanned PDF pages with an
            OCR engine already on the machine (Tesseract, or Windows'
            built-in OCR). It runs only when the user ALSO set
            ``JDOCMUNCH_OCR=1`` in config: two keys, so an agent can't turn
            OCR on alone. None (default) inherits this index's stored choice;
            False turns it off for this index. Every OCR section is marked
            ``text_source: "ocr"`` and the response's ``ocr`` block says what
            ran. Nothing is ever installed or downloaded.
        ocr_budget_seconds: time budget for OCR in this call (default 60 s;
            0 = unlimited, which the CLI uses). A document that can't finish
            is skipped as ``ocr_budget_exhausted`` and resumes on the next
            call from its per-page cache.
        ocr_max_pages: per-document cap on scanned pages OCR reads
            (default 50). Every page is checked for a text layer; a scanned
            page past the cap is skipped as ``ocr_pages_capped``.

    Returns:
        Dict with indexing results. Includes a `changes` list with one
        entry per affected file, capped at CHANGES_CAP (50) entries, with
        `changes_total` (uncapped count) and `changes_truncated`:

            {"doc_path": str,
             "status": "new" | "changed" | "deleted",
             "mtime": ISO8601 string | None}

        Sorted by mtime descending, deleted entries (mtime=None) last, and
        doc_path ascending breaks ties. On a full index every parsed file
        appears with status="new". On an incremental pass that finds no
        change, `changes` is `[]`. The cap is a head cut, so deleted
        entries are dropped first; the `deleted` count is the authority.
    """
    t0 = time.perf_counter()
    folder_path = Path(path).expanduser().resolve()

    if not folder_path.exists():
        return {"success": False, "error": f"Folder not found: {path}"}
    if not folder_path.is_dir():
        return {"success": False, "error": f"Path is not a directory: {path}"}

    use_embeddings = should_embed(use_embeddings)
    warnings = []

    # jdoc#67: normalize a discovered `local/<name>` handle back to its bare
    # storage component so the doc_list_repos -> index_local refresh round trip
    # works. Done before the broad try below so an invalid name returns a clean
    # error rather than the "Indexing failed: ..." wrapper.
    try:
        repo_name = normalize_local_index_name(name, folder_path.name, str(folder_path))
    except ValueError as e:
        return {"success": False, "error": str(e)}
    _reserved = reserved_index_name_suffix(repo_name)
    if _reserved:
        return {"success": False, "error": _reserved_name_error(repo_name, _reserved, bool(name))}
    owner = "local"
    repo_id = f"{owner}/{repo_name}"

    # jdoc#72: when name was omitted and the folder basename wasn't a valid
    # storage component, a safe local name was derived. Surface both labels so
    # the caller can record the durable handle, and warn that an explicit
    # name= overrides it.
    derivation_fields: dict = {}
    if not name and repo_name != folder_path.name:
        derivation_fields = {
            "original_folder_label": folder_path.name,
            "derived_local_name": repo_name,
        }
        warnings.append(
            f"Folder label {folder_path.name!r} is not a valid storage name; "
            f"indexed under the derived handle local/{repo_name}. Pass "
            f'name="<your-name>" to choose your own.'
        )

    # jdoc#81: creation-claim state, initialized outside the broad try so the
    # exception path can release an acquired claim (a failed create must not
    # leave a claim that blocks the retry).
    claim_token: Optional[str] = None
    claim_store = None

    try:
        from ._corpus_identity import (
            candidate_rows,
            corpus_norm_root,
            find_equivalent_indexes,
            find_shaped_full_corpus_indexes,
            selection_descriptor,
            selection_identical,
            selection_is_full,
        )

        explicit_name = bool(name and str(name).strip())
        root_key = corpus_norm_root(folder_path)
        reuse_fields: dict = {}

        # jdoc#116: resolve the effective shaping patterns BEFORE discovery,
        # because inheritance has to change which files the walk visits. A
        # descriptor inherited without the patterns would assert an exclusion
        # the walk did not apply, i.e. an index claiming `full+shape:<hash>`
        # while containing the excluded file. That is worse than the widening
        # it replaces, because today's widening is at least disclosed.
        #
        # None and [] are DIFFERENT and that distinction is the whole fix:
        #   None -> caller said nothing  -> inherit whatever is stored
        #   []   -> caller said "none"   -> widen, and disclose the change
        # Every entry point that omits the argument (the CLI, a watch refresh)
        # gets None, which is precisely the population this issue is about.
        store = DocStore(base_path=storage_path)
        _prior = store.load_index(owner, repo_name)
        if (
            _prior is None and not explicit_name and not paths
            and extra_ignore_patterns is None
        ):
            initial_selection = selection_descriptor(
                None, follow_symlinks=follow_symlinks,
            )
            # Keep the existing selection-aware route when it already matches.
            # Otherwise a named whole corpus may supply the omitted patterns,
            # but a summary row cannot prove what discovery must exclude.
            if not find_equivalent_indexes(
                store, root_key, initial_selection,
                exclude_repo=repo_id, mode="refresh",
            ):
                candidates = find_shaped_full_corpus_indexes(store, root_key)
                pattern_candidates = []
                viable = []
                for entry in candidates:
                    candidate_name = entry["repo"].partition("/")[2]
                    try:
                        candidate = store.load_index(owner, candidate_name)
                    except Exception:
                        candidate = None
                    if candidate is None:
                        return {
                            "success": False,
                            "error": "corpus_identity_unavailable",
                            "candidates": candidate_rows([entry]),
                            "hint": (
                                "The existing index could not be loaded. "
                                "Select its name explicitly after resolving "
                                "the load failure. No index was modified."
                            ),
                        }
                    # A shape digest alone cannot supply omitted ignore patterns.
                    if not candidate.corpus_shape_patterns:
                        continue
                    pattern_candidates.append(entry)
                    if (
                        not candidate.source_root
                        or corpus_norm_root(Path(candidate.source_root).resolve()) != root_key
                        or not selection_is_full(candidate.corpus_selection)
                    ):
                        continue
                    recovered_selection = selection_descriptor(
                        None,
                        extra_ignore_patterns=candidate.corpus_shape_patterns,
                        follow_symlinks=follow_symlinks,
                    )
                    if selection_identical(candidate.corpus_selection, recovered_selection):
                        viable.append((entry, candidate))
                if len(viable) > 1:
                    return {
                        "success": False,
                        "error": "ambiguous_corpus_identity",
                        "candidates": candidate_rows([entry for entry, _ in viable]),
                        "total_matches": len(viable),
                        "hint": (
                            "Multiple existing indexes can supply the omitted "
                            "corpus shape. Pass name= selecting one to refresh. "
                            "No index was created or modified."
                        ),
                    }
                if viable:
                    entry, _prior = viable[0]
                    reuse_fields = {
                        "reused_established_handle": True,
                        "requested_handle": repo_id,
                        "established_handle": entry["repo"],
                    }
                    repo_name = entry["repo"].partition("/")[2]
                    repo_id = f"{owner}/{repo_name}"
                elif pattern_candidates:
                    return {
                        "success": False,
                        "error": "corpus_shape_unrecoverable",
                        "candidates": candidate_rows(pattern_candidates),
                        "total_candidates": len(pattern_candidates),
                        "hint": (
                            "The stored corpus shape cannot be reproduced "
                            "with the current settings and stored patterns. "
                            "Pass name= and the intended shaping arguments "
                            "explicitly. No index was created or modified."
                        ),
                    }
        inherited_patterns: list = []
        if extra_ignore_patterns is None and _prior is not None:
            inherited_patterns = list(
                getattr(_prior, "corpus_shape_patterns", None) or []
            )
            if inherited_patterns:
                extra_ignore_patterns = inherited_patterns

        # [ocr] extra: the call's key (explicit, or the index's stored choice
        # when the caller said nothing) AND the user's config key.
        if ocr is None:
            ocr_requested = bool(getattr(_prior, "ocr_requested", False)) if _prior is not None else False
        else:
            ocr_requested = bool(ocr)
        ocr_state = _OcrState(
            requested=ocr_requested,
            budget_seconds=ocr_budget_seconds,
            max_pages=ocr_max_pages,
            cache_dir=office_cache_dir(store.base_path),
        )

        requested_rels: list = []
        # v1.103.0: per-reason skip tally from the full discovery walk — the
        # index-time half of the coverage contract. Only a full walk (no
        # explicit `paths`) records it; a subset call is not a coverage claim.
        walk_skip_counts: dict = {}
        walk_skip_paths: dict = {}
        if paths:
            (
                doc_files, discover_warnings, requested_rels, abs_mtimes,
                discovered_count,
            ) = _resolve_explicit_paths(
                folder_path,
                list(paths),
                max_files=max_files,
                follow_symlinks=follow_symlinks,
                include_dot_dirs=include_dot_dirs,
            )
        else:
            doc_files, discover_warnings, discovered_count, abs_mtimes = discover_doc_files(
                folder_path,
                max_files=max_files,
                extra_ignore_patterns=extra_ignore_patterns,
                include_dot_dirs=include_dot_dirs,
                follow_symlinks=follow_symlinks,
                sort_by=sort_by,
                skip_counts=walk_skip_counts,
                skip_paths=walk_skip_paths,
            )
        warnings.extend(discover_warnings)

        initial_git_state = (local_git_head(folder_path), False)
        existing_index = store.load_index(owner, repo_name)

        # --- jdoc#81: corpus-identity resolution BEFORE any persistent write.
        # An equivalent local source (same normalized root + a covering durable
        # selection) must not gain a second physical index just because a
        # different name was supplied. Explicitly selecting an existing handle
        # stays refreshable; an explicit *conflicting* name returns a conflict;
        # several equivalent legacy indexes return bounded ambiguity — never a
        # guess, never another copy.
        from ..storage.corpus_claims import claim_key, release_claim, try_claim

        call_selection = selection_descriptor(
            requested_rels if paths else None,
            extra_ignore_patterns=extra_ignore_patterns,
            follow_symlinks=follow_symlinks,
        )
        # jdoc#82: two relations, deliberately distinct. Identity (symmetric,
        # order-independent) drives conflict and ambiguity; refresh coverage
        # (directional — a full index also absorbs a temporary subset call)
        # drives only omitted-name routing to an established handle.
        identity_matches = find_equivalent_indexes(
            store, root_key, call_selection, exclude_repo=repo_id, mode="identity"
        )
        equivalents = identity_matches if explicit_name else find_equivalent_indexes(
            store, root_key, call_selection, exclude_repo=repo_id, mode="refresh"
        )

        if existing_index is None and equivalents:
            if explicit_name:
                # jdoc#82 invariant 2: several identity matches are NEVER
                # ordered into a winner — registry order must not promote an
                # established handle. Only a single match names one.
                if len(equivalents) > 1:
                    return {
                        "success": False,
                        "error": "ambiguous_corpus_identity",
                        "requested_handle": repo_id,
                        "candidates": candidate_rows(equivalents),
                        "total_matches": len(equivalents),
                        "hint": (
                            "Multiple existing indexes cover this source "
                            "equally well. Pass name= selecting one of the "
                            "candidates to refresh it, or delete_index the "
                            "duplicates. No new index was created."
                        ),
                    }
                est = equivalents[0]
                return {
                    "success": False,
                    "error": "corpus_already_indexed",
                    "requested_handle": repo_id,
                    "established_handle": est.get("repo", ""),
                    "candidates": candidate_rows(equivalents),
                    "total_matches": len(equivalents),
                    "hint": (
                        f"This documentation source is already indexed as "
                        f"'{est.get('repo', '')}'. Refresh it with "
                        f"index_local(path=..., name='{est.get('name') or est.get('repo', '')}'), "
                        f"or delete_index it first if you intend to re-home the "
                        f"corpus. No new index was created."
                    ),
                }
            if len(equivalents) == 1:
                est = equivalents[0]
                reuse_fields = {
                    "reused_established_handle": True,
                    "requested_handle": repo_id,
                    "established_handle": est.get("repo", ""),
                }
                repo_name = est.get("name") or est.get("repo", "").partition("/")[2]
                repo_id = f"{owner}/{repo_name}"
                existing_index = store.load_index(owner, repo_name)
            else:
                return {
                    "success": False,
                    "error": "ambiguous_corpus_identity",
                    "candidates": candidate_rows(equivalents),
                    "total_matches": len(equivalents),
                    "hint": (
                        "Multiple existing indexes cover this source equally "
                        "well. Pass name= selecting one of the candidates to "
                        "refresh it. No new index was created."
                    ),
                }
        elif existing_index is not None and not explicit_name and equivalents:
            # The derived handle exists AND other equivalent indexes exist —
            # the caller hasn't selected one, so guessing is not allowed.
            all_candidates = [{
                "repo": repo_id,
                "source_root": str(folder_path),
                "indexed_at": existing_index.indexed_at,
            }] + candidate_rows(equivalents)
            return {
                "success": False,
                "error": "ambiguous_corpus_identity",
                "candidates": all_candidates[:5],
                "total_matches": 1 + len(equivalents),
                "hint": (
                    "Multiple existing indexes cover this source equally well. "
                    "Pass name= selecting one of the candidates to refresh it. "
                    "No index was created or modified."
                ),
            }


        # jdoc#31: when explicit `paths` target an existing incremental index,
        # an empty resolution is not a dead end — every listed file may have
        # been deleted from disk, and the subset-scoped diff below must still
        # run to remove them. Every other shape keeps the early return.
        can_diff_subset = bool(
            paths and requested_rels and incremental and existing_index is not None
        )
        if not doc_files and not can_diff_subset:
            err: dict = {"success": False, "error": "No documentation files found"}
            # jdoc#130: the purest form of the defect. A corpus whose every
            # candidate was dropped for SIZE reported "No documentation files
            # found" -- which reads as "there is nothing here" when the truth
            # is "there is something here and I refused it". This is the one
            # payload where the caller has no file_count to be suspicious of.
            err.update(_coverage_skips_block(walk_skip_counts, walk_skip_paths))
            if warnings:
                err["warnings"] = warnings
            return err

        # jdoc#83 (Item B): collect Git evidence ONCE for this request —
        # used by the worktree gate below and persisted as identity metadata
        # on every save path. Non-Git folders come back in_git=False and keep
        # exactly the pre-#83 behavior.
        from ._worktree_corpus import (
            ResolutionRequest,
            collect_git_evidence,
            count_provisional_for_root,
            filter_lineage_candidates,
            legacy_sibling_handles,
            resolve_worktree_corpus,
            worktree_claim_key,
            CORPUS_IDENTITY_VERSION,
            PROVISIONAL_PER_ROOT_CAP,
            REASON_PROVISIONAL_CAP,
            REASON_PROVISIONAL_CREATED,
            RECONCILIATION_PROVISIONAL,
        )

        wt_evidence = collect_git_evidence(folder_path)
        branch_local = str(worktree_mode or "reuse_equivalent") == "branch_local"
        lineage_kwargs: dict = {}
        if wt_evidence.lineage_state == "confirmed":
            lineage_kwargs = {
                "worktree_lineage_key": wt_evidence.lineage_key,
                "repo_relative_root": wt_evidence.relative_root,
                "corpus_identity_version": CORPUS_IDENTITY_VERSION,
            }

        # jdoc#87 Part C.2 — explicit-intent legacy reconciliation precheck.
        # Every precondition failure is a fail-closed error BEFORE any write:
        # the caller asked for a destructive-capable operation, so a call that
        # cannot be proven eligible must not silently degrade into an ordinary
        # refresh. Omitted intent keeps refresh backfill-only (LC2-01).
        legacy_ctx: Optional[dict] = None
        if legacy_reconcile is not None:
            from ._worktree_corpus import REASON_LEGACY_NOT_APPLICABLE

            mode_str = str(legacy_reconcile).strip().lower()
            if mode_str not in ("report", "apply"):
                return {
                    "success": False,
                    "error": (
                        f"Invalid legacy_reconcile: {legacy_reconcile!r}. "
                        "Use 'report' (prove without changing anything) or "
                        "'apply' (prove, then retire the selected legacy "
                        "handle)."
                    ),
                }

            def _c2_refused(detail: str) -> dict:
                return {
                    "success": False,
                    "error": REASON_LEGACY_NOT_APPLICABLE,
                    "requested_handle": repo_id,
                    "detail": detail,
                    "hint": (
                        "Nothing was written. Re-run without "
                        "legacy_reconcile for an ordinary refresh."
                    ),
                }

            if not explicit_name:
                return _c2_refused(
                    "legacy_reconcile requires an explicit name= selecting "
                    "the legacy handle — the selected handle is the only "
                    "possible loser, so it is never derived or guessed."
                )
            if existing_index is None:
                return _c2_refused(
                    f"No index named '{repo_id}' exists. C.2 applies only "
                    "to an existing pre-1.102 fieldless legacy index."
                )
            if paths:
                return _c2_refused(
                    "legacy_reconcile requires a FULL refresh; a paths= "
                    "subset cannot certify the whole corpus."
                )
            if branch_local:
                return _c2_refused(
                    "legacy_reconcile requires the default worktree_mode; "
                    "branch_local opts out of lineage-based identity, which "
                    "the proof depends on."
                )
            if (
                getattr(existing_index, "reconciliation_state", "") or ""
            ) == RECONCILIATION_PROVISIONAL:
                return _c2_refused(
                    "The selected handle is provisional, not a pre-1.102 "
                    "legacy index. Provisionals reconcile through the "
                    "graduation path (Part C.1), not legacy_reconcile."
                )
            if (
                int(getattr(existing_index, "corpus_identity_version", 0) or 0) != 0
                or (getattr(existing_index, "worktree_lineage_key", "") or "")
            ):
                return _c2_refused(
                    "The selected handle already carries corpus-identity "
                    "fields; C.2 applies only to handles proven fieldless "
                    "at call start. Modern duplicates reconcile through the "
                    "supersession path automatically."
                )
            if wt_evidence.lineage_state != "confirmed":
                return _c2_refused(
                    "Git lineage could not be confirmed for this path, and "
                    "retirement requires hard Git-verified proof. Re-run "
                    "once Git evidence is available."
                )
            if mode_str == "report":
                # jdoc#88 QA-03: report is proof-only and diverts BEFORE the
                # refresh — the shipped path refreshed first, rewriting the
                # legacy index whenever source files changed, exactly when
                # the documented read-only guarantee mattered. The read-only
                # resolver proves from stored snapshots + live Git evidence.
                return _report_legacy_reconcile(
                    store, owner, repo_name, repo_id, folder_path,
                    wt_evidence, call_selection, existing_index, t0,
                )
            legacy_ctx = {
                "store": store, "owner": owner, "repo_name": repo_name,
                "repo_id": repo_id, "folder_path": folder_path,
                "wt_evidence": wt_evidence, "call_selection": call_selection,
                "mode": mode_str, "t0": t0,
            }
            # Under C.2 intent the selected handle stays FIELDLESS: backfill
            # is the ordinary refresh's job (LC2-01), and writing identity
            # fields here would make a retry after a mid-flight failure
            # (cleanup_incomplete, conflict) flunk the fieldless-at-call-start
            # gate. Certification (head_sha/sha_certified) still refreshes —
            # the proof needs it; identity fields are not certification.
            lineage_kwargs = {}

        def _wt_decision() -> "object":
            candidates = filter_lineage_candidates(
                store.list_repos(), wt_evidence, allow_containment=False
            )
            # The requesting root's own same-root indexes were handled by the
            # Item A block; exclude the target handle itself defensively.
            candidates = [c for c in candidates if c.get("repo") != repo_id]
            return resolve_worktree_corpus(
                ResolutionRequest(
                    tool="index_local",
                    evidence=wt_evidence,
                    selection=call_selection,
                    branch_local=branch_local,
                ),
                candidates,
            )

        if existing_index is None and not branch_local and wt_evidence.in_git:
            decision = _wt_decision()
            if decision.status == "reusable":
                # PRD 9.3: reuse returns the established handle. It never
                # refreshes, retargets, or writes anything.
                latency_ms = int((time.perf_counter() - t0) * 1000)
                return {
                    "success": True,
                    "repo": decision.established_handle,
                    "reused_established_handle": True,
                    "requested_path": str(folder_path),
                    "message": (
                        "An established index for this documentation corpus "
                        "already exists in a linked worktree and is proven "
                        "fresh; it was reused. No index was created."
                    ),
                    "worktree_resolution": decision.to_public(did_write=False),
                    "_meta": {"latency_ms": latency_ms},
                }
            if decision.status in ("reference_only", "related", "ambiguous", "unknown"):
                out = {
                    "success": False,
                    "error": decision.reason_code,
                    "worktree_resolution": decision.to_public(did_write=False),
                }
                if decision.next_action:
                    out["hint"] = decision.next_action
                return out
            # decision.status == "created": creation may proceed under claim.

        # jdoc#80 Part B (B1/B3): quarantine on failed Git verification. When
        # both common-dir probes were UNAVAILABLE (timeout/missing/OS error —
        # not a clean not-a-repo answer) and we are creating a new index, the
        # index is stamped provisional (authority-free; no lineage key; NO
        # graduation path in Part B). Before creating, enforce the per-root cap
        # (B3): a large pile of provisional indexes for one source_root is an
        # anomaly, so creation beyond the cap fails closed and loud rather than
        # accreting silently.
        # jdoc#80 Part C: graduation. A provisional index being FULLY refreshed
        # (no `paths` subset, not branch-local) while Git lineage is now
        # CONFIRMED may graduate in place, reconcile to an established index, or
        # (ambiguous/diverged) stay provisional and fail closed (§4.2). Subset
        # refreshes and still-unverifiable Git never graduate (I1/I3).
        graduating = False
        reconciliation_disclosure = None
        if (
            existing_index is not None
            and getattr(existing_index, "reconciliation_state", "") == RECONCILIATION_PROVISIONAL
            and not paths
            and not branch_local
            and wt_evidence.lineage_state == "confirmed"
        ):
            grad = _resolve_graduation(
                store, owner, repo_name, repo_id, folder_path,
                existing_index, wt_evidence, call_selection, t0,
            )
            if grad["return"] is not None:
                return grad["return"]
            graduating = bool(grad["graduate"])
            reconciliation_disclosure = grad["disclosure"]

        provisional_state = ""
        if existing_index is not None:
            # A refresh carries forward the existing reconciliation state,
            # UNLESS this refresh graduates the index (Part C), which clears it.
            provisional_state = (
                "" if graduating
                else getattr(existing_index, "reconciliation_state", "") or ""
            )
        elif wt_evidence.verification_failed:
            existing_provisional = count_provisional_for_root(
                store.list_repos(), str(folder_path)
            )
            if existing_provisional >= PROVISIONAL_PER_ROOT_CAP:
                return {
                    "success": False,
                    "error": REASON_PROVISIONAL_CAP,
                    "requested_path": str(folder_path),
                    "provisional_count": existing_provisional,
                    "provisional_cap": PROVISIONAL_PER_ROOT_CAP,
                    "hint": (
                        "Git lineage could not be verified for this path and the "
                        "number of provisional (reconciliation-pending) indexes "
                        "for this source root has reached the cap. Resolve the Git "
                        "verification failure (the git binary, a timeout, or "
                        "permissions), or delete_index the stale provisional "
                        "indexes. No new index was created."
                    ),
                }
            provisional_state = RECONCILIATION_PROVISIONAL

        # jdoc#81: about to create a brand-new index — close the concurrent-
        # create race with an atomic claim. The loser of the race routes to the
        # winner's handle instead of creating a duplicate physical index.
        # jdoc#83: worktree-translated identities contend on ONE claim keyed by
        # lineage + relative location + selection, so two worktrees racing to
        # create the same logical corpus still produce a single winner;
        # branch-local and non-Git creation keep the exact-path key.
        if existing_index is None:
            wt_key = None if branch_local else worktree_claim_key(
                wt_evidence, call_selection
            )
            key = wt_key or claim_key(root_key, call_selection)
            acquired, existing_claim = try_claim(
                store.base_path, key, repo_id, root_key, call_selection,
                index_exists=lambda r: store.load_index(
                    r.partition("/")[0], r.partition("/")[2]
                ) is not None,
            )
            if acquired:
                claim_token = key
                claim_store = store
                # jdoc#83 R11: resolve AGAIN while holding the claim — a
                # competitor may have established the corpus between the
                # first resolution and the claim. A changed decision returns
                # the new result; creation proceeds only if still permitted.
                if not branch_local and wt_evidence.in_git:
                    recheck = _wt_decision()
                    if recheck.status != "created":
                        release_claim(store.base_path, claim_token)
                        claim_token = None
                        if recheck.status == "reusable":
                            latency_ms = int((time.perf_counter() - t0) * 1000)
                            return {
                                "success": True,
                                "repo": recheck.established_handle,
                                "reused_established_handle": True,
                                "requested_path": str(folder_path),
                                "message": (
                                    "An established index for this corpus was "
                                    "created concurrently and is proven fresh; "
                                    "it was reused. No index was created."
                                ),
                                "worktree_resolution": recheck.to_public(did_write=False),
                                "_meta": {"latency_ms": latency_ms},
                            }
                        out = {
                            "success": False,
                            "error": recheck.reason_code,
                            "worktree_resolution": recheck.to_public(did_write=False),
                        }
                        if recheck.next_action:
                            out["hint"] = recheck.next_action
                        return out
            elif existing_claim is None:
                # jdoc#82 invariant 1: a claim exists but its ownership payload
                # is not readable — a winner is mid-creation and its identity is
                # unknown. Creating anyway is exactly the two-physical-indexes
                # race; refuse with no persistent write.
                return {
                    "success": False,
                    "error": "corpus_creation_in_progress",
                    "requested_handle": repo_id,
                    "hint": (
                        "Another process is currently creating an index for "
                        "this documentation source. Retry shortly, or call "
                        "doc_resolve_repo to find the established handle once "
                        "creation completes. No new index was created."
                    ),
                }
            elif existing_claim.get("repo") not in ("", repo_id):
                claimed_repo = existing_claim["repo"]
                if explicit_name:
                    return {
                        "success": False,
                        "error": "corpus_already_indexed",
                        "requested_handle": repo_id,
                        "established_handle": claimed_repo,
                        "hint": (
                            f"This documentation source is already established "
                            f"(or being created) as '{claimed_repo}'. Refresh it "
                            f"through that handle, or delete_index it first. "
                            f"No new index was created."
                        ),
                    }
                reuse_fields = {
                    "reused_established_handle": True,
                    "requested_handle": repo_id,
                    "established_handle": claimed_repo,
                }
                repo_name = claimed_repo.partition("/")[2] or repo_name
                repo_id = f"{owner}/{repo_name}"
                existing_index = store.load_index(owner, repo_name)

        # The mtimes from discover_doc_files / _resolve_explicit_paths are
        # keyed by absolute Path; key them by relative path instead, to
        # match current_files and index.file_hashes.
        mtimes_by_relpath: dict = {}
        for fp in doc_files:
            try:
                rel = fp.relative_to(folder_path).as_posix()
            except ValueError:
                continue
            mt = abs_mtimes.get(fp)
            if mt is not None:
                mtimes_by_relpath[rel] = mt

        # Read all discovered files
        current_files: dict = {}
        for file_path in doc_files:
            if not validate_path(folder_path, file_path):
                continue
            try:
                rel_path = file_path.relative_to(folder_path).as_posix()
            except ValueError:
                continue
            try:
                if file_path.suffix.lower() in OFFICE_EXTENSIONS:
                    # Binary office document: convert to Markdown locally
                    # (parser/office.py); the converted text becomes the
                    # stored/indexed representation, same as other
                    # transformed formats (.ipynb/.html/...).
                    content = convert_office(
                        file_path, cache_dir=office_cache_dir(store.base_path)
                    )
                    if ocr_state.wants(file_path, content):
                        ocr_text, ocr_skip = ocr_state.read(file_path, rel_path, warnings)
                        if ocr_skip:
                            if not paths:
                                _count_skip(
                                    walk_skip_counts, ocr_skip,
                                    str(rel_path), walk_skip_paths,
                                )
                            continue
                        if ocr_text is not None:
                            content = ocr_text
                    if not has_readable_text(content):
                        # A scanned PDF: name it and leave it out, never store
                        # an empty document that reads as indexed.
                        warnings.append(no_text_warning(rel_path))
                        ocr_state.explain_unread(warnings)
                        if not paths:
                            _count_skip(
                                walk_skip_counts, NO_TEXT_REASON,
                                str(rel_path), walk_skip_paths,
                            )
                        continue
                else:
                    # newline="" preserves CRLF/CR so byte offsets and hashes
                    # address the real on-disk bytes, matching the GitHub leg
                    # and the disk file (#52). Path.read_text lacks newline
                    # before 3.13, so use open(). errors="replace" stays for
                    # invalid UTF-8.
                    with open(file_path, encoding="utf-8", errors="replace", newline="") as fh:
                        content = fh.read()
                parsed_content = preprocess_content(content, rel_path)
                current_files[rel_path] = parsed_content
            except Exception as e:
                warnings.append(f"Failed to read {file_path}: {e}")
                if not paths:
                    _count_skip(
                        walk_skip_counts, "read_error",
                        str(rel_path), walk_skip_paths,
                    )
        if not paths:
            for _rel in ocr_state.capped:
                _count_skip(walk_skip_counts, "ocr_pages_capped", _rel, walk_skip_paths)

        final_git_state = (local_git_head(folder_path), False)
        head_sha, source_dirty = stable_local_git_state(initial_git_state, final_git_state)
        cert_paths = set(current_files.keys())
        if existing_index is not None:
            cert_paths.update(existing_index.doc_paths)
        if local_git_paths_dirty(folder_path, cert_paths):
            source_dirty = True
        paths_tracked = local_git_paths_tracked(folder_path, current_files.keys())
        if head_sha and not paths_tracked:
            source_dirty = True
        sha_certified = bool(head_sha and not source_dirty and paths_tracked)

        # --- jdoc#109: embedding-model rotation forces a full re-embed ---
        # ⚠⚠ This has to sit BEFORE the incremental branch, not inside it. The
        # reported repro rotates the model and touches no file, so the branch
        # below returns "No changes detected" without ever calling
        # embed_sections — the stale 384-dim sidecar survives under a 768-dim
        # encoder and every later search dies on the product. Escalating to the
        # full path is what actually re-embeds, and it already passes
        # prune=True, which is the only caller that purges the old identity.
        embedding_rotation_fields: dict = {}
        if use_embeddings and existing_index is not None:
            from ..embeddings import cache as _emb_cache
            from ..embeddings import provider as _emb_provider

            # ⚠ Read the identity from the provider module, NOT the name bound
            # into this module at import. `embed_sections` writes the sidecar
            # header from the provider module's own view, so reading it from
            # anywhere else lets the detector disagree with the writer and
            # report a rotation that never happened.
            # ⚠ jdoc#126: `sidecar_identity`, not `_provider_identity` — the
            # writer applies the FastEmbed alias and a reader that skips it
            # sees a rotation on every index for a corpus that never moved.
            _sidecar_identity = _emb_provider.sidecar_identity
            _active_provider = _emb_provider.get_provider_name() or ""
            if _active_provider:
                _active_provider, _active_model, _active_dim = _sidecar_identity(
                    _active_provider
                )
                # jdoc#111: the embed char cap is part of the identity, so
                # raising JDOCMUNCH_EMBED_CHARS escalates exactly like a model
                # change. Without this, a cap change on an unchanged corpus
                # would report success and keep the short-text vectors.
                _active_chars = _emb_provider._embed_chars()
                _stored = _emb_cache.identity(storage_path, owner, repo_name)
                if _stored is not None and not _emb_cache.identity_matches(
                    _stored, _active_provider, _active_model, _active_dim,
                    _active_chars,
                ):
                    # ⚠⚠ A paid cloud provider is NOT auto-escalated. This path
                    # is reachable from `watch.py`, a background daemon that
                    # calls index_local on every file-change batch and prints
                    # only "re-indexed N file(s)" — so an unattended service
                    # would re-send the whole corpus to a billed third party
                    # and the disclosure below would never reach a human.
                    # Same reasoning as jcm's `refresh` forcing summaries off:
                    # a scheduled job must not bill unasked. Identity can also
                    # flip with no user action at all (an openai-compatible
                    # endpoint restarted on another model reprobes a new dim),
                    # so "they changed the model, they must want this" does not
                    # hold. `JDOCMUNCH_ALLOW_PAID_EMBEDDINGS` is the existing,
                    # documented consent signal — reuse it rather than minting
                    # a second one. `--rebuild` stays the explicit override.
                    _is_paid = (
                        _active_provider
                        in _emb_provider._PAID_CLOUD_EMBEDDING_PROVIDERS
                        and not _emb_provider._paid_embeddings_allowed()
                    )
                    embedding_rotation_fields = {
                        "embedding_rotation": {
                            "from": _stored,
                            "to": {
                                "provider": _active_provider,
                                "model": _active_model,
                                "dim": _active_dim,
                                "embed_chars": _active_chars,
                            },
                            "action": "rebuild_required" if _is_paid
                            else "full_re_embed",
                        }
                    }
                    if _is_paid:
                        # Left stale on purpose: the vectors are the wrong
                        # width, which search degrades and discloses, and that
                        # is recoverable. Silently spending is not.
                        embedding_rotation_fields["embedding_rotation"]["reason"] = (
                            f"{_active_provider} is a paid cloud provider; "
                            "re-embedding the corpus was not performed "
                            "automatically"
                        )
                        embedding_rotation_fields["embedding_rotation"]["fix"] = (
                            "re-index with --rebuild (or incremental=false), or "
                            "set JDOCMUNCH_ALLOW_PAID_EMBEDDINGS=1 to allow "
                            "automatic re-embedding"
                        )
                        use_embeddings = False
                    else:
                        # A re-embed of the whole corpus is a real cost, so it
                        # is disclosed above rather than done quietly.
                        incremental = False

        # --- Incremental path ---
        if incremental and existing_index is not None:
            changed, new, deleted = store.detect_changes(owner, repo_name, current_files)

            # jdoc#31: `paths` narrows current_files to a subset, so the
            # corpus-wide diff above marks every unlisted indexed file as
            # deleted. Rescope deletions to what the caller actually listed:
            # an indexed file is deleted only when a requested entry covers it
            # (exact file, or under a listed directory) and it was not read
            # back from disk. Unlisted files are never pruned.
            if paths:
                old_files = set(existing_index.file_hashes)
                if any(req in ("", ".") for req in requested_rels):
                    covered = old_files  # the root itself was listed
                else:
                    covered = {
                        fp for fp in old_files
                        if any(fp == req or fp.startswith(req + "/")
                               for req in requested_rels)
                    }
                deleted = sorted(covered - set(current_files))

            # jdoc#81: a full-corpus refresh (re)asserts the durable selection;
            # a subset-scoped `paths` refresh never redefines it.
            selection_kwargs = {} if paths else {"corpus_selection": call_selection}
            if ocr is not None:
                # An explicit OCR choice is stored even on a subset refresh.
                selection_kwargs["ocr_requested"] = ocr_requested
            # jdoc#116: persist the patterns alongside the descriptor. Storing
            # only the digest is what made this defect unfixable-in-place: the
            # descriptor records THAT the corpus was shaped and never HOW, so
            # nothing downstream could reapply the exclusion. Written on the
            # same `not paths` branch as the descriptor, so the two can never
            # disagree about whether this call redefined the selection.
            if not paths:
                selection_kwargs["corpus_shape_patterns"] = sorted(
                    {p for p in (extra_ignore_patterns or []) if isinstance(p, str) and p}
                )
            # jdoc#80 Part C: a graduating full refresh clears the provisional
            # flag (the incremental save otherwise carries it forward). The
            # `not paths` graduation gate means this only fires on a full
            # refresh, where lineage_kwargs are also written below.
            if graduating:
                selection_kwargs["reconciliation_state"] = ""
            # jdoc#83: a full-corpus refresh of the established handle also
            # backfills/validates the worktree identity metadata (PRD 11 —
            # backfill happens on explicit refresh, never during discovery).
            if not paths and lineage_kwargs:
                selection_kwargs.update(lineage_kwargs)
            # jdoc#82 invariant 4: when a corpus-shaping input changed the
            # durable selection, the identity change is reconciled and
            # DISCLOSED — stored coverage never shifts under an unchanged
            # identity. (Legacy "" normalizes to "full": backfill is silent.)
            selection_changed_fields: dict = {}
            if not paths:
                stored_sel = getattr(existing_index, "corpus_selection", "") or "full"
                if stored_sel != call_selection:
                    selection_changed_fields = {
                        "corpus_selection_changed": {
                            "from": stored_sel,
                            "to": call_selection,
                        }
                    }
                    # jdoc#116: an index written before patterns were persisted
                    # carries `full+shape:<hash>` with nothing to reapply. We
                    # cannot inherit it, so this call widens the corpus exactly
                    # as before — but silence here is what the issue is about.
                    # Say that the shape is unrecoverable and name the remedy.
                    if (
                        extra_ignore_patterns is None
                        and "+shape:" in stored_sel
                        and not getattr(existing_index, "corpus_shape_patterns", None)
                    ):
                        warnings.append(
                            f"This index was shaped ({stored_sel}) by an older "
                            "version that recorded the descriptor but not the "
                            "patterns, so the exclusion cannot be reapplied "
                            "automatically and this refresh has WIDENED the "
                            "corpus. Re-run once with the patterns to make them "
                            "durable: index_local(extra_ignore_patterns=[...]) "
                            "or --extra-ignore-pattern on the CLI."
                        )
            if not changed and not new and not deleted:
                updated = existing_index
                if (
                    normalize_commit_sha(existing_index.head_sha) != head_sha
                    or bool(existing_index.source_dirty) != bool(source_dirty)
                    or bool(existing_index.sha_certified) != bool(sha_certified)
                    or getattr(existing_index, "source_root", "") != str(folder_path)
                    or (not paths and getattr(existing_index, "corpus_selection", "") != call_selection)
                    or (
                        not paths
                        and bool(lineage_kwargs)
                        and getattr(existing_index, "worktree_lineage_key", "")
                        != lineage_kwargs.get("worktree_lineage_key", "")
                    )
                ):
                    updated = store.incremental_save(
                        owner=owner, name=repo_name,
                        changed_files=[], new_files=[], deleted_files=[],
                        new_sections=[], raw_files={}, doc_types={},
                        head_sha=head_sha,
                        source_dirty=source_dirty,
                        sha_certified=sha_certified,
                        source_root=str(folder_path),
                        **selection_kwargs,
                    ) or existing_index
                latency_ms = int((time.perf_counter() - t0) * 1000)
                nochange_result: dict = {
                    "success": True,
                    "message": "No changes detected",
                    "repo": f"{owner}/{repo_name}",
                    "folder_path": str(folder_path),
                    "incremental": True,
                    # jdoc#109: the full-rebuild payload has always reported
                    # this and the incremental ones did not, so a caller could
                    # not tell "embeddings are fine" from "embeddings were
                    # never touched". Absence is not a status.
                    "semantic_search": bool(use_embeddings) and get_provider_name() is not None,
                    "changed": 0, "new": 0, "deleted": 0,
                    **_changes_fields([]),
                    # v1.147.0: a duplicate already on disk is still there on a
                    # run that changed nothing, so this payload reports it from
                    # the stored sections like the other two do.
                    **duplicate_anchor_fields(updated.sections if updated else []),
                    "_meta": {"latency_ms": latency_ms},
                }
                nochange_result.update(derivation_fields)
                nochange_result.update(reuse_fields)
                # jdoc#109: a gated paid rotation returns HERE, not through the
                # full path. Without this the one payload that most needs the
                # disclosure — "nothing changed, and your vectors are stale" —
                # would be the one that omits it.
                nochange_result.update(embedding_rotation_fields)
                _attach_provider_failure(nochange_result)
                ocr_state.attach(nochange_result)
                _attach_reconciliation_outcome(
                    nochange_result, graduating, reconciliation_disclosure
                )
                nochange_result.update(selection_changed_fields)
                _add_commit_fields(nochange_result, updated)
                # jdoc#15: report truncation even when nothing changed,
                # since the visible-corpus boundary is unchanged.
                if discovered_count > max_files:
                    nochange_result["truncated"] = True
                    nochange_result["discovered"] = discovered_count
                    nochange_result["indexed"] = len(doc_files)
                else:
                    nochange_result["truncated"] = False
                # jdoc#130: `truncated` answers only the max_files question,
                # so it says False while an oversize file is on the floor.
                # Attached to ALL THREE payloads — nochange included, because
                # "nothing changed" is the run whose caller is least likely to
                # look anywhere else (the jdoc#109 lesson).
                nochange_result.update(
                    _coverage_skips_block(walk_skip_counts, walk_skip_paths)
                )
                return _finish_legacy_reconcile(nochange_result, legacy_ctx)

            files_to_parse = set(changed) | set(new)
            new_sections = []
            raw_subset: dict = {}
            doc_types: dict = {}
            parse_failed = False

            for rel_path in files_to_parse:
                content = current_files[rel_path]
                raw_subset[rel_path] = content
                ext = rel_path.rsplit(".", 1)[-1].lower() if "." in rel_path else ""
                try:
                    sections = parse_file(content, rel_path, repo_id)
                    ocr_state.mark(rel_path, sections)
                    if sections:
                        new_sections.extend(sections)
                        doc_types[f".{ext}"] = doc_types.get(f".{ext}", 0) + 1
                except Exception as e:
                    warnings.append(f"Failed to parse {rel_path}: {e}")
                    parse_failed = True

            new_sections = summarize_sections(new_sections, use_ai=use_ai_summaries)
            _annotate_roles(new_sections)
            embedding_batch = None
            if use_embeddings:
                embedding_batch = prepare_embeddings(
                    new_sections,
                    owner=owner, name=repo_name, storage_path=storage_path,
                )

            # jdoc#142: the BM25 stats pass inside incremental_save reads
            # every kept section body; the sidecar rebuild below needs every
            # body again. Record them once and reuse.
            content_sink: dict = {}
            sidecar_skips: dict = {}
            compact_embeddings = bool(
                not paths and deleted and not parse_failed
                and discovered_count <= max_files
                and not any(walk_skip_counts.get(r) for r in _ACTIONABLE_SKIP_REASONS)
            )
            if not paths and deleted and not compact_embeddings:
                sidecar_skips["embedding_compaction"] = {
                    "reason": "compaction_declined",
                    "detail": "Embedding compaction was not attempted because discovery or parsing was incomplete.",
                }
            updated = store.incremental_save(
                owner=owner, name=repo_name,
                changed_files=changed, new_files=new, deleted_files=deleted,
                new_sections=new_sections, raw_files=raw_subset, doc_types=doc_types,
                content_sink=content_sink,
                embedding_batch=embedding_batch,
                compact_embeddings=compact_embeddings,
                sidecar_skips=sidecar_skips,
                # jdoc#136: the walk already read every mtime for `changes`;
                # persisting the touched ones is what makes list_docs work.
                file_mtimes=_iso_mtimes(mtimes_by_relpath, raw_subset),
                head_sha=head_sha,
                source_dirty=source_dirty,
                sha_certified=sha_certified,
                source_root=str(folder_path),
                **selection_kwargs,
            )

            # jdoc#117: rebuild the derived sidecars here too. They used to run
            # on the full-index path ONLY, so on any incrementally-refreshed
            # index get_related_sections answered from whenever the last FULL
            # index ran -- unbounded staleness, and silent because this path
            # never attempted the write.
            #
            # The persisted section dicts carry no body text (Section.to_dict
            # drops it), so hydrate through the store's byte-range loader before
            # building; the in-memory raw text for files touched THIS run is not
            # on disk under the old byte offsets yet, so it shadows the loader.
            if updated is not None:
                try:
                    reloaded = store.load_index(owner, repo_name)
                    _loader = getattr(reloaded, "_content_loader", None) if reloaded else None
                    # ⚠ The index's loader opens the file once PER SECTION. The
                    # stats pass no longer fills the sink when the posting rows
                    # cover the kept sections (it reads nothing then), so this is
                    # the only pass left that reads kept bodies, and it is the
                    # per-section `open` storm #142 removed. One document at a
                    # time, because a document's sections are contiguous.
                    _held: dict = {}

                    def _kept_body(doc_path: str, start: int, end: int) -> str:
                        if not doc_path or end <= start:
                            return ""
                        if doc_path not in _held:
                            _held.clear()
                            data = None
                            try:
                                fp = store._safe_content_path(
                                    store._content_dir(owner, repo_name), doc_path)
                                if fp:
                                    with open(fp, "rb") as fh:
                                        data = fh.read()
                            except OSError:
                                data = None
                            _held[doc_path] = data
                        data = _held[doc_path]
                        if data is None:
                            return ""
                        return data[start:end].decode("utf-8", errors="replace")

                    def _content_for(sec: dict) -> str:
                        buf = raw_subset.get(sec.get("doc_path", ""))
                        start = int(sec.get("byte_start", 0))
                        end = int(sec.get("byte_end", 0))
                        if buf is not None and end > start:
                            return buf[start:end]
                        # ⚠ After raw_subset: a file touched this run is
                        # rewritten, so only KEPT documents' old reads are
                        # still valid, and those are all the sink holds.
                        seen = content_sink.get((sec.get("doc_path", ""), start, end))
                        if seen is not None:
                            return seen
                        if _loader is None:
                            return ""
                        try:
                            return _kept_body(sec.get("doc_path", ""), start, end) or ""
                        except Exception:
                            return ""

                    sidecar_skips.update(_write_sidecars(
                        storage_path, owner, repo_name,
                        _sidecar_view(updated.sections, content_for=_content_for),
                    ))
                except Exception as _e:
                    sidecar_skips["all"] = {"reason": "error", "detail": str(_e)[:200]}

            incremental_changes = _build_changes_list(
                new=list(new),
                changed=list(changed),
                deleted=list(deleted),
                mtimes_by_relpath=mtimes_by_relpath,
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            result = {
                "success": True,
                "repo": f"{owner}/{repo_name}",
                "folder_path": str(folder_path),
                "incremental": True,
                "changed": len(changed), "new": len(new), "deleted": len(deleted),
                "section_count": len(updated.sections) if updated else 0,
                **duplicate_anchor_fields(updated.sections if updated else []),
                "indexed_at": updated.indexed_at if updated else "",
                "semantic_search": use_embeddings and get_provider_name() is not None,
                **_changes_fields(incremental_changes),
                "_meta": {"latency_ms": latency_ms},
            }
            # jdoc#107: a coverage collapse must be visible in the response.
            _attach_embedding_coverage(
                result, storage_path=storage_path, owner=owner,
                name=repo_name, index=updated, warnings=warnings,
            )
            result.update(derivation_fields)
            result.update(reuse_fields)
            # jdoc#109: a gated paid rotation with changed files lands here.
            result.update(embedding_rotation_fields)
            result.update(selection_changed_fields)
            # jdoc#117: same disclosure as the full path.
            if sidecar_skips:
                result["sidecars_skipped"] = sidecar_skips
                if sidecar_skips.get("dedup"):
                    result["dedup_skipped"] = sidecar_skips["dedup"]
            _attach_reconciliation_outcome(
                result, graduating, reconciliation_disclosure
            )
            _add_commit_fields(result, updated)
            result.update(
                _coverage_skips_block(walk_skip_counts, walk_skip_paths)
            )
            # jdoc#15: surface truncation on the incremental path too.
            if discovered_count > max_files:
                result["truncated"] = True
                result["discovered"] = discovered_count
                result["indexed"] = len(doc_files)
                warnings.append(
                    f"max_files cap hit: indexed {len(doc_files)} of "
                    f"{discovered_count} discovered files. Raise max_files "
                    f"to capture the rest."
                    + _cap_hit_cli_hint(folder_path, name, discovered_count)
                )
            else:
                result["truncated"] = False
            _append_long_run_hint(warnings, latency_ms, folder_path, name)
            ocr_state.attach(result)
            if warnings:
                result["warnings"] = warnings
            return _finish_legacy_reconcile(result, legacy_ctx)

        # --- Full index path ---
        all_sections = []
        doc_types = {}
        raw_files: dict = {}
        parsed_files = []
        # v1.103.0: files that were read and parsed but yielded zero sections
        # are invisible to search — an absence claim must disclose them.
        no_sections_count = 0

        for rel_path, content in current_files.items():
            ext = f".{rel_path.rsplit('.', 1)[-1].lower()}" if "." in rel_path else ""
            try:
                sections = parse_file(content, rel_path, repo_id)
                ocr_state.mark(rel_path, sections)
                if sections:
                    all_sections.extend(sections)
                    doc_types[ext] = doc_types.get(ext, 0) + 1
                    raw_files[rel_path] = content
                    parsed_files.append(rel_path)
                else:
                    no_sections_count += 1
            except Exception as e:
                warnings.append(f"Failed to parse {rel_path}: {e}")
                no_sections_count += 1

        if not all_sections:
            if claim_token and claim_store is not None:
                release_claim(claim_store.base_path, claim_token)
            return {"success": False, "error": "No sections extracted from files"}

        all_sections = summarize_sections(all_sections, use_ai=use_ai_summaries)
        _annotate_roles(all_sections)
        embedding_batch = None
        if use_embeddings:
            # jdoc#107: prune ONLY here. This pass holds the whole corpus, so
            # the sidecar it writes is authoritative and stale vectors for
            # removed sections should go. The incremental path above must NOT
            # prune — its `sections` is just the changed documents.
            embedding_batch = prepare_embeddings(
                all_sections,
                owner=owner, name=repo_name, storage_path=storage_path,
            )

        # v1.103.0: coverage contract from the full discovery walk. Recorded
        # only when the walk covered the whole corpus (no explicit `paths`);
        # a full re-walk overwrites the prior block (self-heals), incremental
        # saves carry it forward unchanged. Empty = unknown, never fabricated.
        coverage_block: dict = {}
        if not paths:
            from datetime import datetime, timezone
            coverage_block = {
                "walk": "full",
                "files_indexed": len(parsed_files),
                "no_sections_count": no_sections_count,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            }
            nonzero_skips = {k: v for k, v in walk_skip_counts.items() if v}
            if nonzero_skips:
                coverage_block["skip_counts"] = nonzero_skips

        # jdoc#62: persist the core index BEFORE the optional sidecars. The
        # sidecars (the related-graph build especially) are best-effort
        # enrichment; a slow or failing one must never delay or block the
        # index that retrieval actually needs.
        sidecar_skips: dict = {}
        saved = store.save_index(
            owner=owner,
            name=repo_name,
            sections=all_sections,
            raw_files=raw_files,
            doc_types=doc_types,
            file_mtimes=_iso_mtimes(mtimes_by_relpath, raw_files),
            head_sha=head_sha,
            source_dirty=source_dirty,
            sha_certified=sha_certified,
            source_root=str(folder_path),
            corpus_selection=call_selection,
            # jdoc#116: the CREATE path needs this as much as the refresh path.
            # Persisting only on refresh would mean a corpus shaped at creation
            # (the common case, and the reporter's) still had nothing to
            # inherit, so the very first CLI re-index would widen it anyway.
            corpus_shape_patterns=sorted(
                {p for p in (extra_ignore_patterns or []) if isinstance(p, str) and p}
            ),
            ocr_requested=ocr_requested,
            reconciliation_state=provisional_state,
            coverage=coverage_block or None,
            embedding_batch=embedding_batch,
            sidecar_skips=sidecar_skips,
            **lineage_kwargs,
        )

        # jdoc#117: all four derived sidecars, in one place, each reporting its
        # own skip. See _write_sidecars for why the bare passes are gone.
        sidecar_skips.update(_write_sidecars(
            storage_path, owner, repo_name, _sidecar_view(all_sections)
        ))
        dedup_skipped = sidecar_skips.get("dedup")

        # v1.29.0: opt-in autotune. Runs the v1.23 weight tuner on this
        # repo's accumulated ranking events; no-op when telemetry isn't
        # enabled. Failures swallowed.
        autotune_result = None
        if autotune:
            try:
                from .tune_weights import tune_weights as _tune_weights
                autotune_result = _tune_weights(
                    repo=f"{owner}/{repo_name}",
                    storage_path=storage_path,
                )
            except Exception:
                autotune_result = None

        full_changes = _build_changes_list(
            new=list(parsed_files),
            changed=[],
            deleted=[],
            mtimes_by_relpath=mtimes_by_relpath,
        )

        latency_ms = int((time.perf_counter() - t0) * 1000)
        result = {
            "success": True,
            "repo": f"{owner}/{repo_name}",
            "folder_path": str(folder_path),
            "indexed_at": saved.indexed_at,
            "file_count": len(parsed_files),
            "section_count": len(all_sections),
            **duplicate_anchor_fields(all_sections),
            "doc_types": doc_types,
            "files": parsed_files[:20],
            "semantic_search": use_embeddings and get_provider_name() is not None,
            **_changes_fields(full_changes),
            "_meta": {"latency_ms": latency_ms},
        }
        # jdoc#107: same disclosure on the full path. A prune that wrote fewer
        # vectors than sections is exactly as invisible here.
        _attach_embedding_coverage(
            result, storage_path=storage_path, owner=owner,
            name=repo_name, index=saved, warnings=warnings,
        )
        result.update(derivation_fields)
        result.update(reuse_fields)
        # jdoc#109: say that the run escalated and why. A caller who asked for
        # an incremental refresh and silently got a full corpus re-embed has
        # been billed for something it did not request.
        result.update(embedding_rotation_fields)
        # jdoc#82 invariant 4 disclosure on the full-replace path too.
        if existing_index is not None:
            _stored_sel = getattr(existing_index, "corpus_selection", "") or "full"
            if _stored_sel != call_selection:
                result["corpus_selection_changed"] = {
                    "from": _stored_sel,
                    "to": call_selection,
                }
        _add_commit_fields(result, saved)
        if autotune_result is not None:
            result["autotune"] = autotune_result
        # jdoc#103: disclose a skipped near-duplicate sidecar. Additive key,
        # omitted when the sidecar ran, per the omit-when-empty convention.
        if dedup_skipped:
            result["dedup_skipped"] = dedup_skipped
        # jdoc#117: the other three sidecars disclose failure the same way.
        # `dedup_skipped` is RETAINED above rather than folded into this block:
        # 1.x forbids removing a response key that already ships.
        if sidecar_skips:
            result["sidecars_skipped"] = sidecar_skips

        # jdoc#80 Part B (B1): disclose reconciliation quarantine. A provisional
        # index was created because Git lineage could not be verified; it is
        # authority-free and reconciliation-pending (no graduation ships in
        # Part B). Surfaced as a structured block, not just a note string.
        if getattr(saved, "reconciliation_state", "") == RECONCILIATION_PROVISIONAL:
            result["reconciliation"] = {
                "state": RECONCILIATION_PROVISIONAL,
                "reason_code": REASON_PROVISIONAL_CREATED,
                "detail": (
                    "Git lineage could not be verified for this path (the Git "
                    "common-directory probe was unavailable, not a clean "
                    "not-a-repository answer), so this index is marked "
                    "provisional and reconciliation-pending. It will not be "
                    "reused as an established corpus by linked-worktree calls "
                    "until it is reconciled. Re-run once Git is reachable to "
                    "index it normally."
                ),
            }
        else:
            # jdoc#80 Part C: a full (non-incremental) refresh that graduated a
            # previously provisional index reaches this create/replace path;
            # surface the graduated / ambiguous / diverged outcome.
            _attach_reconciliation_outcome(
                result, graduating, reconciliation_disclosure
            )

        # jdoc#80 Part B (B2): disclose a pre-1.102 sibling. When a fresh index
        # was created and an older (identity-fieldless) index for a plausibly
        # equivalent corpus exists, the duplicate is no longer silent — the
        # caller can reindex the legacy corpus to bring it into the lineage
        # system. Non-blocking hint.
        if existing_index is None:
            _legacy = legacy_sibling_handles(store.list_repos(), str(folder_path))
            if _legacy:
                result["legacy_index_present"] = {
                    "handles": _legacy,
                    "detail": (
                        "One or more existing indexes (created before the "
                        "corpus-identity fields) may cover this same "
                        "documentation corpus from a different worktree or "
                        "path. A separate index was created here. To bring the "
                        "older index into the lineage system, re-run "
                        "index_local against its path."
                    ),
                }

        result.update(_coverage_skips_block(walk_skip_counts, walk_skip_paths))
        # jdoc#15: surface truncation as structured top-level fields so
        # callers can detect it programmatically, not just from a free-text
        # note string. `truncated` is False when the corpus fit entirely
        # under the cap; True when the cap was hit. `discovered` is the
        # full match count (capped at max_files * safety ceiling).
        if discovered_count > max_files:
            result["truncated"] = True
            result["discovered"] = discovered_count
            result["indexed"] = len(doc_files)
            warnings.append(
                f"max_files cap hit: indexed {len(doc_files)} of "
                f"{discovered_count} discovered files. Raise max_files to "
                f"capture the rest."
                + _cap_hit_cli_hint(folder_path, name, discovered_count)
            )
            result["note"] = (
                f"Folder has many files; indexed first {max_files} of "
                f"{discovered_count}. Raise max_files to include the rest."
            )
        else:
            result["truncated"] = False

        _append_long_run_hint(warnings, latency_ms, folder_path, name)
        ocr_state.attach(result)
        if warnings:
            result["warnings"] = warnings

        return _finish_legacy_reconcile(result, legacy_ctx)

    except Exception as e:
        if claim_token and claim_store is not None:
            try:
                from ..storage.corpus_claims import release_claim as _release
                _release(claim_store.base_path, claim_token)
            except Exception:
                pass
        return {"success": False, "error": f"Indexing failed: {str(e)}"}
