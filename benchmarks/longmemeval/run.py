"""LongMemEval-S session-level retrieval through Memory Stem's real search path. See README.md in this folder.

Per question: a throwaway vault with one note per haystack session (user turns only, as the official retriever
does), indexed with the production embedder and settings, then searched with the question. Three systems:
  production  Searcher.from_settings, top_k hits, cut by the provider's max_chars line budget (what recall injects)
  ranking     the same Searcher with every cutoff off, top 10 (ranking quality alone)
  bm25        the official flat-bm25 baseline (rank_bm25, whitespace tokens) on the same sessions
Metrics and the skip rules (abstention, no user-side evidence) follow the official src/retrieval code.
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np

from memory_stem.config import DEFAULT_MODEL, Settings
from memory_stem.embedder import FastEmbedder
from memory_stem.index import Index
from memory_stem.notes import Note, NoteStore, _title_from, render
from memory_stem.recall import contentless
from memory_stem.search import Searcher

URL = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/{}"
FILES = {"s": "longmemeval_s_cleaned.json", "oracle": "longmemeval_oracle.json"}
METRICS = ("recall_any@5", "recall_all@5", "ndcg@5", "recall_any@10", "recall_all@10", "ndcg@10")


def dcg(rel, k):
    rel = np.asarray(rel, dtype=float)[:k]
    return float(rel[0] + np.sum(rel[1:] / np.log2(np.arange(2, rel.size + 1)))) if rel.size else 0.0


def scores(ranking: list[int], ids: list[str], gold: set[str]) -> dict[str, float]:
    """Official evaluate_retrieval: recall_any, recall_all and ndcg over the top k of a ranking of corpus indexes."""
    rels = [1 if i in gold else 0 for i in ids]
    out = {}
    for k in (5, 10):
        top = {ids[i] for i in ranking[:k]}
        ideal = dcg(sorted(rels, reverse=True), k)
        out[f"recall_any@{k}"] = float(any(g in top for g in gold))
        out[f"recall_all@{k}"] = float(all(g in top for g in gold))
        out[f"ndcg@{k}"] = dcg([rels[i] for i in ranking[:k]], k) / ideal if ideal else 0.0
    return out


class MemoEmbedder(FastEmbedder):
    """The production embedder, memoised by exact text: haystacks share sessions, so each is embedded once."""

    def __init__(self, model, cache_dir):
        super().__init__(model, cache_dir)
        self.memo: dict[str, np.ndarray] = {}

    def embed(self, texts):
        new = list(dict.fromkeys(t for t in texts if t not in self.memo))
        if new:
            self.memo.update(zip(new, super().embed(new), strict=True))
        return np.vstack([self.memo[t] for t in texts])


def corpus(entry) -> tuple[list[str], list[str], set[str]]:
    """Session texts, session ids and gold ids. An 'answer' session with no user-side evidence is relabelled, as upstream does."""
    texts, ids = [], []
    for sid, sess in zip(entry["haystack_session_ids"], entry["haystack_sessions"], strict=True):
        users = [t for t in sess if t["role"] == "user"]
        texts.append(" ".join(t["content"] for t in users).strip() or "(empty session)")
        ids.append(sid.replace("answer", "noans") if "answer" in sid and not any(t.get("has_answer") for t in users) else sid)
    return texts, ids, {i for i in ids if "answer" in i}


def injected(hits, notes: dict[str, Note], max_chars: int) -> list:
    """provider.prefetch's line format and budget: stop at the first line that would overflow max_chars."""
    used, out = 0, []
    for h in hits:
        n = notes[h.id]
        line = f"- [{n.id}] {n.title} (as of {n.confirmed()}): {n.body[:400]}"
        if used + len(line) > max_chars:
            break
        out.append(h)
        used += len(line)
    return out


def index_sessions(texts: list[str], dates: list[str], emb, tmp: Path, model_cache: Path) -> tuple[Settings, Index, dict[str, Note]]:
    """A throwaway vault with one note per session (note id s000, s001, ... in haystack order), indexed as production does."""
    s = Settings(notes_dir=tmp / "Memory", index_path=tmp / "index.sqlite", model_cache=model_cache)
    s.notes_dir.mkdir(parents=True)
    for i, (text, date) in enumerate(zip(texts, dates, strict=True)):
        p = s.notes_dir / f"{_title_from(text)} {i:03d}.md"  # one note per session, written the way NoteStore reads it
        p.write_text(render(Note(id=f"s{i:03d}", title=p.stem, body=text, created=date[:10].replace("/", "-"), path=p)), encoding="utf-8")
    notes = {n.id: n for n in NoteStore(s.notes_dir).all()}
    idx = Index(s.index_path, emb)
    idx.sync(list(notes.values()))
    return s, idx, notes


def ranking_searcher(s: Settings, idx: Index, emb) -> Searcher:
    """The production searcher with every cutoff off: ranking quality alone."""
    return Searcher(idx, emb, min_cosine=-2.0, strong_cosine=-2.0, rel_margin=1.0, vault_penalty=s.vault_penalty)


def load(split: str, data_dir: Path) -> list[dict]:
    """The LongMemEval split, downloaded on first use."""
    path = data_dir / FILES[split]
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        print(f"downloading {FILES[split]} ...", flush=True)
        urllib.request.urlretrieve(URL.format(FILES[split]), path)  # noqa: S310 fixed https URL
    return json.loads(path.read_text())


def run_question(entry, emb, tmp: Path, model_cache: Path) -> dict[str, dict[str, float]]:
    from rank_bm25 import BM25Okapi

    texts, ids, gold = corpus(entry)
    s, idx, notes = index_sessions(texts, entry["haystack_dates"], emb, tmp, model_cache)
    q, pos = entry["question"], {f"s{i:03d}": i for i in range(len(texts))}
    prod = Searcher.from_settings(s, idx, emb)
    ranking = ranking_searcher(s, idx, emb)
    blank = contentless(q)
    out = {
        "production": [pos[h.id] for h in injected([] if blank else prod.search(q, s.top_k), notes, s.max_chars)],
        "ranking": [pos[h.id] for h in ([] if blank else ranking.search(q, 10))],
        "bm25": [int(i) for i in np.argsort(BM25Okapi([t.split(" ") for t in texts]).get_scores(q.split(" ")))[::-1]],
    }
    idx._db.close()
    return {name: scores(r, ids, gold) | {"returned": float(len(r))} for name, r in out.items()}


def main() -> None:
    ap = argparse.ArgumentParser(description="LongMemEval session retrieval through Memory Stem's search path.")
    ap.add_argument("--split", choices=FILES, default="s")
    ap.add_argument("--data-dir", type=Path, default=Path.home() / ".cache" / "longmemeval")
    ap.add_argument("--model-cache", type=Path, default=Path.home() / ".cache" / "fastembed")
    ap.add_argument("--limit", type=int, default=0, help="first N questions only (smoke test)")
    ap.add_argument("--out", type=Path, help="write per-question scores as JSON lines")
    a = ap.parse_args()
    data = load(a.split, a.data_dir)[: a.limit or None]
    emb = MemoEmbedder(DEFAULT_MODEL, a.model_cache)
    rows, skipped, t0 = [], defaultdict(int), time.time()
    for k, e in enumerate(data):
        if "_abs" in e["question_id"]:
            skipped["abstention"] += 1
            continue
        if not corpus(e)[2]:
            skipped["no user-side evidence"] += 1
            continue
        with tempfile.TemporaryDirectory() as tmp:
            rows.append((e["question_type"], run_question(e, emb, Path(tmp), a.model_cache)))
        if a.out:
            with a.out.open("a") as f:
                f.write(json.dumps({"question_id": e["question_id"], "question_type": e["question_type"], **rows[-1][1]}) + "\n")
        if k % 50 == 0:
            print(f"{k + 1}/{len(data)} {time.time() - t0:.0f}s", flush=True)
    print(f"\nLongMemEval {a.split}: {len(rows)} scored, skipped {dict(skipped)}, {time.time() - t0:.0f}s\n")
    print("| system | " + " | ".join(METRICS) + " | avg returned |\n|---|" + "---|" * (len(METRICS) + 1))
    for name in ("production", "ranking", "bm25"):
        avg = {m: np.mean([r[name][m] for _, r in rows]) for m in (*METRICS, "returned")}
        print(f"| {name} | " + " | ".join(f"{avg[m]:.3f}" for m in METRICS) + f" | {avg['returned']:.2f} |")
    print("\nproduction by question_type (recall_any@5 / recall_all@5):")
    for t in sorted({t for t, _ in rows}):
        rs = [r["production"] for tt, r in rows if tt == t]
        print(f"  {t}: n={len(rs)} {np.mean([r['recall_any@5'] for r in rs]):.3f} / {np.mean([r['recall_all@5'] for r in rs]):.3f}")


if __name__ == "__main__":
    main()
