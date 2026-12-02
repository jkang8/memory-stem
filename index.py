"""Disposable SQLite index over the notes: FTS5 for keywords, float32 blobs for vectors.
Delete the file and it rebuilds from the markdown on the next sync."""
from __future__ import annotations

import re
import sqlite3
import threading
from itertools import accumulate
from pathlib import Path

from .embedder import Embedder, chunks
from .notes import Note

TEXT_VERSION = 3  # bump when Note.search_text(), chunking or the indexed fields change, so old indexes re-embed on open

_STOP = frozenset(
    "a an and are as at be but by do for from how i in is it me my of on or so that the this to was what when where "
    "which who why with you your am can did does will would should could about".split()
)


def fts_query(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1 and w not in _STOP]
    return " OR ".join(f'"{w}"' for w in list(dict.fromkeys(words))[:40])  # cap terms, never slice a quoted string


class Index:
    def __init__(self, path: str | Path, embedder: Embedder):
        self.embedder = embedder
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.RLock()
        self._cache = None
        with self._lock, self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, mtime REAL, vec BLOB)")
            self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, body, tokenize='porter unicode61')")
            key = f"{embedder.name} text{TEXT_VERSION}"
            old = self._db.execute("SELECT v FROM meta WHERE k='model'").fetchone()
            if not old or old[0] != key:  # a different model or indexed text makes old vectors meaningless
                self._db.execute("DELETE FROM notes")
                self._db.execute("DELETE FROM fts")
                self._db.execute("INSERT OR REPLACE INTO meta VALUES('model', ?)", (key,))

    def sync(self, notes: list[Note]) -> tuple[int, int]:
        """Make the index match the active notes. Returns (indexed, removed)."""
        with self._lock:
            active = {n.id: n for n in notes if n.active()}
            known = dict(self._db.execute("SELECT id, mtime FROM notes"))
            gone = [i for i in known if i not in active]
            stale = [n for n in active.values() if known.get(n.id) != n.mtime]
            parts = [chunks(n.search_text()) for n in stale]  # a long note stores one vector per chunk, back to back
            flat = self.embedder.embed([c for p in parts for c in p]) if stale else None
            ends = list(accumulate(len(p) for p in parts))
            with self._db:
                for i in gone + [n.id for n in stale]:
                    self._drop(i)
                for k, n in enumerate(stale):
                    vec = flat[ends[k] - len(parts[k]):ends[k]].tobytes() if flat is not None else None
                    cur = self._db.execute("INSERT INTO notes(id, mtime, vec) VALUES(?,?,?)", (n.id, n.mtime, vec))
                    self._db.execute("INSERT INTO fts(rowid, title, body) VALUES(?,?,?)", (cur.lastrowid, n.index_title(), " ".join((n.body, *n.about, *n.questions))))
            self._cache = None
            return len(stale), len(gone)

    def _drop(self, note_id: str) -> None:
        row = self._db.execute("SELECT rowid FROM notes WHERE id=?", (note_id,)).fetchone()
        if row:
            self._db.execute("DELETE FROM fts WHERE rowid=?", (row[0],))
            self._db.execute("DELETE FROM notes WHERE id=?", (note_id,))

    def keyword(self, query: str, k: int = 20) -> list[tuple[str, float]]:
        q = fts_query(query)
        if not q:
            return []
        with self._lock:
            return [(i, -s) for i, s in self._db.execute(
                "SELECT n.id, bm25(fts) FROM fts JOIN notes n ON n.rowid = fts.rowid "
                "WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT ?", (q, k))]

    def semantic(self, qvec, k: int = 20) -> list[tuple[str, float]]:
        import numpy as np

        ids, mat, starts, _ = self._load(len(qvec))
        if not ids:
            return []
        sims = np.maximum.reduceat(mat @ qvec, starts)  # a note scores as its best chunk
        return [(ids[i], float(sims[i])) for i in np.argsort(-sims)[:k]]

    def words(self, note_id: str) -> int:
        """Word count of a note's indexed text (0 if unknown). Long notes match short queries at lower cosine."""
        return self._cache[3].get(note_id, 0) if self._cache else 0

    def _load(self, dim: int):
        """(ids, chunk matrix, first chunk row of each note, word counts), built once per sync."""
        import numpy as np

        with self._lock:
            if self._cache is not None:
                return self._cache
            rows = self._db.execute("SELECT n.id, n.vec, f.title, f.body FROM notes n JOIN fts f ON f.rowid = n.rowid "
                                    "WHERE n.vec IS NOT NULL").fetchall()
            vecs = [np.frombuffer(r[1], dtype="float32").reshape(-1, dim) for r in rows]
            starts = np.cumsum([0] + [len(v) for v in vecs[:-1]]) if rows else np.zeros(0, int)
            mat = np.vstack(vecs) if rows else np.zeros((0, dim), "float32")
            self._cache = ([r[0] for r in rows], mat, starts, {r[0]: len(f"{r[2]} {r[3]}".split()) for r in rows})
            return self._cache
