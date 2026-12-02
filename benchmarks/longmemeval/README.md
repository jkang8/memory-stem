# LongMemEval retrieval benchmark

Session-level retrieval on [LongMemEval](https://github.com/xiaowu0162/LongMemEval) (ICLR 2025), run through Memory Stem's real search path.

For each question, `run.py` builds a throwaway vault with one note per haystack session (user turns only, as the official retriever does). It indexes the vault with the production embedder and settings, then searches with the question. It reports three systems:

- **production**: `Searcher.from_settings`, `top_k` hits, cut to the provider's `max_chars` line budget. This is what recall injects into a turn.
- **ranking**: the same searcher with every cutoff off, top 10. This measures ranking quality alone.
- **bm25**: the official `flat-bm25` baseline on the same sessions.

The metrics (`recall_any@k`, `recall_all@k`, `ndcg@k`) and the skip rules (abstention questions, and questions whose evidence is only in assistant turns) follow the official `src/retrieval` code.

## Run

From the folder that contains the `memory_stem` package:

```sh
uv run --with-requirements memory_stem/benchmarks/longmemeval/requirements.txt \
  python -m memory_stem.benchmarks.longmemeval.run            # --split oracle, --limit 20, --out scores.jsonl
```

The first run downloads `longmemeval_s_cleaned.json` (277 MB) from Hugging Face (`xiaowu0162/longmemeval-cleaned`) into `~/.cache/longmemeval`, and the embedding model (about 64 MB) into `~/.cache/fastembed`. No data is stored in this repo.

A full run of LongMemEval-S (500 questions, 419 scored) took 30 minutes on an Apple M6 Mac mini (12 cores, CPU only, Python 3.14), mostly embedding about 20k unique sessions. Each session is embedded once and the vector reused across questions.

## Caveats

- Each note is a whole chat session (a few hundred tokens each). Real memories are short facts, so the production floor is tested here outside its usual range.
- The production row copies `provider.prefetch`'s line format and char budget. Upcoming-event and time-window lines are not part of this benchmark.
