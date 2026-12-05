"""Automatic refresh preserves discovery's ignored-ancestor boundary."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from watchfiles import Change

from jdocmunch_mcp import watch
from jdocmunch_mcp.tools.index_local import index_local
from jdocmunch_mcp.tools.list_docs import list_docs


class WatchIgnoredDescendantsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Keep the real batch child provider-free, even in a configured shell.
        settings = mock.patch.dict(os.environ, {
            "JDOCMUNCH_EMBEDDING_PROVIDER": "none",
            "JDOCMUNCH_WATCH_INPROCESS": "0",
            "JDOCMUNCH_SHARE_SAVINGS": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        settings.start()
        self.addCleanup(settings.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.storage = str(self.base / "index")

    def _index(self, root, name, *, patterns=None):
        result = index_local(
            path=str(root), name=name, storage_path=self.storage,
            use_ai_summaries=False, use_embeddings=False,
            extra_ignore_patterns=patterns,
        )
        self.assertTrue(result["success"], result)

    def _doc_paths(self, repo):
        inventory = list_docs(repo, storage_path=self.storage)
        self.assertNotIn("error", inventory)
        return {doc["doc_path"] for doc in inventory["docs"]}

    async def _dispatch(self, sources):
        roots = dict(watch.discover_local_doc_repos(self.storage))
        await watch._handle_changes(
            {(Change.added, str(source)) for source in sources}, roots,
            self.storage, False, True, None,
        )

    async def _descendant_event(self, patterns, *, stored_shape=False):
        root = self.base / "sample-docs"
        root.mkdir()
        (root / "guide.md").write_text("# Guide\nRetained text.\n", encoding="utf-8")
        (root / ".gitignore").write_text(
            "" if stored_shape else patterns, encoding="utf-8",
        )
        self._index(root, "sample-docs", patterns=patterns.splitlines() if stored_shape else None)
        self.assertEqual(self._doc_paths("local/sample-docs"), {"guide.md"})
        source = root / "_generated" / "run" / "deep" / "reference.md"
        source.parent.mkdir(parents=True)
        source.write_text("# Reference\nNew descendant content.\n", encoding="utf-8")
        await self._dispatch([source])
        return self._doc_paths("local/sample-docs")

    async def test_ignored_parent_directory_drops_descendant_event(self):
        self.assertEqual(await self._descendant_event("/_generated/*\n"), {"guide.md"})

    async def test_reincluded_parent_directory_keeps_descendant_event(self):
        self.assertEqual(
            await self._descendant_event("/_generated/*\n!/_generated/run/\n"),
            {"guide.md", "_generated/run/deep/reference.md"},
        )

    async def test_reincluded_file_stays_excluded_when_parent_is_ignored(self):
        self.assertEqual(
            await self._descendant_event("/_generated/*\n!/_generated/run/deep/reference.md\n"),
            {"guide.md"},
        )

    async def test_stored_shape_drops_ignored_parent_descendant(self):
        self.assertEqual(
            await self._descendant_event("/_generated/*\n", stored_shape=True),
            {"guide.md"},
        )

    async def test_nested_corpus_refreshes_under_ignored_outer_directory(self):
        outer = self.base / "outer-docs"
        nested = outer / "_generated" / "nested-docs"
        nested.mkdir(parents=True)
        (outer / "guide.md").write_text("# Outer\nRetained text.\n", encoding="utf-8")
        (outer / ".gitignore").write_text("/_generated/\n", encoding="utf-8")
        (nested / "guide.md").write_text("# Nested\nRetained text.\n", encoding="utf-8")
        self._index(outer, "outer-docs")
        self._index(nested, "nested-docs")
        self.assertEqual(self._doc_paths("local/outer-docs"), {"guide.md"})
        self.assertEqual(self._doc_paths("local/nested-docs"), {"guide.md"})

        ignored = outer / "_generated" / "ignored.md"
        ignored.write_text("# Ignored\nOuter exclusion.\n", encoding="utf-8")
        included = nested / "reference.md"
        included.write_text("# Reference\nNew nested content.\n", encoding="utf-8")
        await self._dispatch([ignored, included])

        self.assertEqual(self._doc_paths("local/nested-docs"), {"guide.md", "reference.md"})
        self.assertEqual(self._doc_paths("local/outer-docs"), {"guide.md"})


if __name__ == "__main__":
    unittest.main()
