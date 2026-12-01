"""The 4-hex collision suffix NoteStore.add() puts in a file name is not part of what gets embedded or indexed."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from memory_stem.index import Index
from memory_stem.notes import NoteStore

from .helpers import FakeEmbedder


class TitleSuffixTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = NoteStore(Path(self.dir.name) / "Memory")

    def tearDown(self):
        self.dir.cleanup()

    def test_own_collision_suffix_is_not_indexed(self):
        self.store.add("Hotel is Harbor Inn.", title="Boston hotel")
        dup = self.store.add("Hotel is Pier Inn.", title="Boston hotel")
        self.assertEqual(dup.title, f"Boston hotel {dup.id[-4:]}")  # the file name stays unique
        self.assertEqual(dup.index_title(), "Boston hotel")
        self.assertEqual(dup.search_text(), replace(dup, title="Boston hotel").search_text())

    def test_stacked_suffixes_from_a_supersede_chain_are_stripped(self):
        self.store.add("Bus 12 at 8.", title="Commute")
        mid = self.store.add("Bus 12 at 8:10.", title="Commute")  # "Commute <mid tail>"
        new = self.store.add("Bus 14 at 8:10.", title=mid.title, supersedes=mid.id)  # "Commute <mid tail> <new tail>"
        self.assertEqual(new.title, f"Commute {mid.id[-4:]} {new.id[-4:]}")
        self.assertEqual(new.index_title(), "Commute")

    def test_hex_looking_words_that_are_not_suffixes_stay(self):
        for title in ("Taxes 2025", "Corner cafe", "Taxes 2025 beef"):
            n = self.store.add("Something true.", title=title)
            self.assertEqual(n.index_title(), title)
            self.assertIn(title, n.search_text())

    def test_index_keyword_title_has_no_suffix(self):
        self.store.add("Hotel is Harbor Inn.", title="Boston hotel")
        dup = self.store.add("Hotel is Pier Inn.", title="Boston hotel")
        with tempfile.TemporaryDirectory() as tmp:
            idx = Index(Path(tmp) / "i.sqlite", FakeEmbedder())
            idx.sync(self.store.all())
            self.assertEqual([i for i, _ in idx.keyword(dup.id[-4:])], [])

    def test_index_built_with_old_text_rebuilds_on_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "i.sqlite"
            e = FakeEmbedder()
            idx = Index(path, e)
            idx._db.execute("UPDATE meta SET v='fake' WHERE k='model'")  # what an index from before this change holds
            idx._db.commit()
            n = self.store.add("Hotel is Harbor Inn.", title="Boston hotel")
            idx.sync([n])
            self.assertEqual(Index(path, e).sync([n]), (1, 0))  # re-embedded without touching the note
            self.assertEqual(Index(path, e).sync([n]), (0, 0))  # and only once


if __name__ == "__main__":
    unittest.main()
