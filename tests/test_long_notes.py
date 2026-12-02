import tempfile
import unittest
from pathlib import Path

import numpy as np

from memory_stem.embedder import Embedder, chunks
from memory_stem.index import Index
from memory_stem.notes import NoteStore
from memory_stem.search import Searcher


class Fixed(Embedder):
    """Every note vector is [1, 0]; queries ('QUERY ...') sit at a chosen cosine to it."""
    name = "fixed"

    def __init__(self, cos):
        self.cos = cos

    def embed(self, texts):
        return np.array([[self.cos, float(np.sqrt(1 - self.cos ** 2))] if t.startswith("QUERY") else [1.0, 0.0]
                         for t in texts], dtype="float32")


class Truncating(Embedder):
    """Sees only the first 300 words, like a model with a token limit. Axis 0 = 'hotel', axis 1 = anything else."""
    name = "trunc"

    def embed(self, texts):
        out = np.zeros((len(texts), 2), dtype="float32")
        for r, t in enumerate(texts):
            words = t.lower().split()[:300]
            out[r, 0] = words.count("hotel")
            out[r, 1] = 0.05
        return out / np.linalg.norm(out, axis=1, keepdims=True)


def hits(cos, body, query, **kw):
    with tempfile.TemporaryDirectory() as tmp:
        store, e = NoteStore(Path(tmp) / "Memory"), Fixed(cos)
        idx = Index(Path(tmp) / "i.sqlite", e)
        store.add(body, title="trip")
        idx.sync(store.all())
        return len(Searcher(idx, e, min_cosine=0.6, strong_cosine=0.62, **kw).search(query, 3))


LONG = "Hotel is Harbor Inn. " + "we talked about many other things that day " * 20  # over 120 words


class LongNoteFloorTest(unittest.TestCase):
    def test_long_note_gets_lower_floor(self):
        self.assertEqual(hits(0.5, LONG, "QUERY hotel", long_words=120, long_min_cosine=0.45), 1)

    def test_short_note_keeps_floor(self):
        self.assertEqual(hits(0.5, "Hotel is Harbor Inn.", "QUERY hotel", long_words=120, long_min_cosine=0.45), 0)

    def test_long_note_still_needs_keyword_below_strong(self):
        self.assertEqual(hits(0.5, LONG, "QUERY zzzz", long_words=120, long_min_cosine=0.45), 0)

    def test_off_by_default(self):
        self.assertEqual(hits(0.5, LONG, "QUERY hotel"), 0)


class ChunkTest(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(chunks("a short note"), ["a short note"])

    def test_long_text_chunks_overlap_and_cover_the_tail(self):
        words = [f"w{i}" for i in range(1000)]
        parts = chunks(" ".join(words))
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[-1].split()[-1], "w999")
        self.assertTrue(all(len(p.split()) <= 256 for p in parts))

    def test_tail_of_long_note_is_found(self):
        body = "notes " * 400 + "hotel is Harbor Inn"
        with tempfile.TemporaryDirectory() as tmp:
            store, e = NoteStore(Path(tmp) / "Memory"), Truncating()
            idx = Index(Path(tmp) / "i.sqlite", e)
            log = store.add(body, title="log")
            store.add("bus to work", title="commute")
            idx.sync(store.all())
            qv = e.embed_query("hotel")
            assert qv is not None
            got = idx.semantic(qv[0], 5)
            self.assertEqual(len(got), 2)  # one hit per note, not per chunk
            self.assertEqual(got[0][0], log.id)
            self.assertGreater(got[0][1], 0.9)


if __name__ == "__main__":
    unittest.main()
