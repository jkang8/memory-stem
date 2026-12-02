# LongMemEval benchmarks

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

## End-to-end QA

`qa.py` answers every LongMemEval-S question from Memory Stem's retrieval and scores the answers:

- **Retrieval**: the `ranking` system above (cutoffs off, not the production path), top 5 sessions.
- **Reader**: the official `run_generation.py` prompt. It gets the 5 full sessions (user and assistant turns, JSON, sorted by date, with session dates) and the question date, and answers step by step.
- **Grader**: the official per-type judge prompt from `evaluate_qa.py`, including the abstention prompt for `_abs` questions. A response counts as correct if it contains "yes", as upstream does.

Reader and grader both run through headless `claude -p` on your Claude login, with Claude Code's system prompt replaced by one line and tools, MCP servers, settings sources, slash commands, session saving and thinking turned off. That leaves under 1k tokens of overhead per call. Both prompts are read from your LongMemEval clone at run time; none of its code is copied here.

```sh
git clone https://github.com/xiaowu0162/LongMemEval    # tested at 9e0b455
uv run --with-requirements memory_stem/benchmarks/longmemeval/requirements.txt \
  python -m memory_stem.benchmarks.longmemeval.qa --longmemeval LongMemEval   # --limit 5, --work DIR, --retrieve-only
```

The run is resumable. Retrieval rows, answers, verdicts and every call's token usage are appended to JSON lines in `--work` (default `~/.cache/longmemeval/qa`), so rerunning continues where it stopped. At the end it prints accuracy overall and by type with 95% Wilson intervals, the retrieval-vs-reading split and token totals.

Cost of all 500 questions at the default concurrency of 2:
- **Time:** about 35 minutes of reader and grader calls, after the retrieval pass (about 30 minutes on CPU the first time).
- **Tokens:** about 13M on a Claude subscription, all on the default `sonnet` model and 1,000 calls in total. A reader call is about 25k tokens; a grader call is about 1.3k.

Differences from the paper's setup:
- The reader and grader are Claude Sonnet, not GPT-4o.
- `claude -p` can't set temperature 0 or the token caps.
- A one-line system prompt replaces Claude Code's default.
- Retrieval is Memory Stem's ranking, not the paper's retrievers.

Scores are therefore not directly comparable to published LongMemEval results.
