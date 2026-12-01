"""Save-time warning when a new note states a different specific than a current note on the same subject."""
import json
import tempfile
import unittest
from pathlib import Path

from memory_stem import checks
from memory_stem.index import Index
from memory_stem.notes import NoteStore
from memory_stem.search import Searcher
from memory_stem.tests.helpers import FakeEmbedder
from memory_stem.tools import Tools

PORT_OLD = "Hotel guest wifi admin page is at 192.168.4.1:8080."
PORT_NEW = "Hotel guest wifi admin page is at 192.168.4.1:9090."
ACCT_OLD = "Hotel booking account is sam@example.com."
ACCT_NEW = "Hotel booking account is alex@example.com."


class ClashesTest(unittest.TestCase):
    def test_changed_port_and_email_clash(self):
        self.assertTrue(checks.clashes(PORT_NEW, PORT_OLD))
        self.assertTrue(checks.clashes(ACCT_NEW, ACCT_OLD))

    def test_restating_or_dropping_a_detail_does_not_clash(self):
        self.assertEqual(checks.clashes("The stay's wifi page: 192.168.4.1:8080, guest login.", PORT_OLD), [])
        self.assertEqual(checks.clashes("Hotel guest wifi has an admin page.", PORT_OLD), [])

    def test_kinds_only_one_note_has_do_not_clash(self):
        self.assertEqual(checks.clashes("Hotel checkout is 11am.", ACCT_OLD), [])


class SaveWarningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store = NoteStore(Path(self.tmp.name) / "Memory")
        e = FakeEmbedder()
        idx = Index(Path(self.tmp.name) / "i.sqlite", e)
        self.t = Tools(store, Searcher(idx, e, 0.5), lambda: idx.sync(store.all()))

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, **a):
        return json.loads(self.t.handle(name, a))

    def conflict(self, r):
        return "may contradict" in r.get("warning", "")

    def test_conflicting_port_warns_and_names_the_note(self):
        old = self.call("ms_remember", content=PORT_OLD, title="wifi")
        r = self.call("ms_remember", content=PORT_NEW, title="wifi2")
        self.assertTrue(r["ok"])
        self.assertTrue(self.conflict(r))
        self.assertIn(old["id"], r["warning"])
        self.assertIn(f"supersedes={old['id']}", r["warning"])
        self.assertIn("8080", r["warning"])

    def test_conflicting_account_warns(self):
        old = self.call("ms_remember", content=ACCT_OLD, title="acct")
        r = self.call("ms_remember", content=ACCT_NEW, title="acct2")
        self.assertTrue(self.conflict(r))
        self.assertIn(old["id"], r["warning"])

    def test_draft_warns_too(self):
        self.call("ms_remember", content=PORT_OLD, title="wifi")
        self.assertTrue(self.conflict(self.call("ms_draft", content=PORT_NEW, title="wifi2")))

    def test_consistent_restatement_does_not_warn_of_a_conflict(self):
        self.call("ms_remember", content=PORT_OLD, title="wifi")
        r = self.call("ms_remember", content="Hotel stay: the guest wifi admin page is 192.168.4.1:8080.", title="wifi2")
        self.assertFalse(self.conflict(r))  # it may still get the near-duplicate warning, which is right

    def test_unrelated_note_does_not_warn(self):
        self.call("ms_remember", content=PORT_OLD, title="wifi")
        r = self.call("ms_remember", content="Bus commute to work leaves 10.0.0.2:8080 dashboard at 8am.", title="bus")
        self.assertNotIn("warning", r)

    def test_save_with_supersedes_does_not_warn(self):
        old = self.call("ms_remember", content=PORT_OLD, title="wifi")
        r = self.call("ms_remember", content=PORT_NEW, title="wifi2", supersedes=old["id"])
        self.assertFalse(self.conflict(r))


if __name__ == "__main__":
    unittest.main()
