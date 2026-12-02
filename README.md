# Memory Stem

Long-term memory for [Hermes Agent](https://hermes-agent.nousresearch.com), stored as plain markdown files.

Each memory is one note in a folder you choose. Before every turn, Memory Stem recalls up to four relevant notes. The agent saves and corrects memories through tools; nothing is captured from the chat automatically.

## Install

```sh
hermes plugins install https://github.com/jkang8/memory-stem
hermes pm install
hermes memory setup
```

The plugin install asks for `VAULT_DIR`, the folder of markdown notes. If you skip it, set `VAULT_DIR` in the environment Hermes runs in. In `hermes memory setup`, choose `memory_stem` (or set `memory.provider` to `memory_stem` in your Hermes config).

The first time it starts, Memory Stem downloads a small embedding model (`BAAI/bge-small-en-v1.5`, about 64 MB) from Hugging Face into Hermes's cache folder. After that, indexing and search run locally and Memory Stem makes no other network calls. If the download fails, search falls back to keywords only.

## Configuration

| Variable | Required | Description |
|----------|----------|-------------|
| `VAULT_DIR` | yes | Folder of markdown notes (the vault). Other notes here are searchable, read-only |
| `VAULT_MEMORY_DIR` | no | Where memories are written. Default `$VAULT_DIR/Memory` |
| `MEMORY_STEM_RECALL_STATUS` | no | Set to `0` to hide the "recalled N memories" line in chat. Recall still runs |

There is no default path. If neither variable is set, the provider reports itself unavailable.

Optional files in the memory folder. Edits take effect on the next turn.

| File | Purpose |
|------|---------|
| `Profile.md` | Bullet points included in every session |
| `Aliases.md` | Nicknames expanded in searches, e.g. `- the shop = Acme Bike Repair` |

## Tools

| Tool | Description |
|------|-------------|
| `ms_remember` | Save a fact. `supersedes` corrects an existing note and keeps the old one as history |
| `ms_search` | Search memories and vault notes |
| `ms_draft` | Propose a memory. Drafts are not recalled until approved |
| `ms_review` | List, approve or reject drafts |
| `ms_forget` | Hide a memory from recall. The file is kept |
| `ms_verify` | Mark a memory as confirmed still true today. Recall shows it "as of" that date |

`ms_remember` and `ms_draft` always save, but they can return a `warning`. It flags a past date with no `expires`, a near-duplicate of a current note, or a current note on the same subject that gives a different address, email, dollar amount, time or date. For the last two, pass `supersedes=<id>` if the new note replaces the old one.

A note tagged `event` with an `expires` date shows up once a day in the two weeks before it expires, even when nothing in the chat matches it.

Memory Stem regenerates `Index.md` (every current memory) and `About/<subject>.md` (one page per `about` subject, so Obsidian's graph links related notes). Don't edit them by hand.

## Note format

```markdown
---
id: 20261016-1750-4ab8
verified: 2026-10-17
tags: [travel, event]
about: [Harbor Inn]
expires: 2026-10-25
questions: [Where am I staying?]
---
Hotel is Harbor Inn, Oct 18-24.
```

Notes are the source of truth. The search index (SQLite plus local [fastembed](https://github.com/qdrant/fastembed) embeddings) is a cache and rebuilds from the files. Files that look like credentials are never indexed, and neither are vault pages with no prose (link indexes, Dataview dashboards, lists of IDs). Pasting only a code, token or URL recalls nothing.

## Benchmark

Session-level retrieval on [LongMemEval](https://github.com/xiaowu0162/LongMemEval)-S (ICLR 2025): each haystack chat session (user turns only) is one note, the question is the query, and a hit is a session that holds the answer. Abstention questions and questions whose evidence is only in assistant turns are excluded, as in the official retrieval eval (n = 419).

| System | recall_any@5 | recall_all@5 | ndcg@5 | recall_any@10 | recall_all@10 | ndcg@10 |
|---|---|---|---|---|---|---|
| Memory Stem, production path (top 3, 1500-char budget: what recall injects) | 0.854 | 0.537 | 0.700 | – | – | – |
| Memory Stem, ranking only (cutoffs off, top 10) | 0.969 | 0.907 | 0.913 | 0.988 | 0.959 | 0.924 |
| Official flat-bm25 baseline, same data | 0.888 | 0.742 | 0.772 | 0.926 | 0.823 | 0.794 |

The production path returns 1.67 notes per question on average. Its length-aware floor and long-note chunking were tuned on a fixed-seed half of the questions and checked once on the other half; the table covers all 419.

What this is not: it is not question-answering accuracy (no LLM reads the results), and it is not the larger M split that the paper's retrieval tables use. Recall is also checked against a private regression set of real questions, which stays out of this repo.

**End-to-end QA (LongMemEval-S, all 500).** Memory Stem's ranking alone (cutoffs off, not the production path) picks the top 5 sessions. The full sessions, with their dates, go into the official reader prompt. Claude Sonnet 5.5 is both reader and grader, using the official per-type judge prompts. The official grader is GPT-4o, so these scores are not directly comparable to published scores from other systems.

| Questions | n | Accuracy (95% CI) |
|---|---|---|
| **All** | 500 | **91.2%** (88.4–93.4) |
| knowledge-update | 78 | 97.4% (91.1–99.3) |
| multi-session | 133 | 84.2% (77.1–89.4) |
| single-session-assistant | 56 | 98.2% (90.6–99.7) |
| single-session-preference | 30 | 83.3% (66.4–92.7) |
| single-session-user | 70 | 100% (94.8–100) |
| temporal-reasoning | 133 | 88.7% (82.2–93.0) |
| abstention (included above) | 30 | 86.7% (70.3–94.7) |

Most errors come from retrieval. When every answer session was in the top 5, 414/421 answers were correct. When any was missing, 16/49 were.

Reproduce: see [benchmarks/longmemeval](benchmarks/longmemeval/README.md). A full retrieval run takes about 30 minutes on an Apple M6 Mac mini (CPU only).

## Development

Commands, layout and the rules for changes are in [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
