"""LongMemEval-S question answering on top of Memory Stem's ranking. See README.md in this folder.

Per question: Memory Stem ranks the haystack sessions (run.py's 'ranking' system: cutoffs off, not the production
path) and the top 5 full sessions (user and assistant turns, with their dates) go into the official LongMemEval reader
prompt with the question date. The official per-type judge prompt grades the answer. Reader and grader both run through
headless `claude -p` on the caller's Claude login, with Claude Code's system prompt replaced and tools, MCP servers,
settings and slash commands off. Both prompts are read from a LongMemEval clone (--longmemeval), not copied here.

Resumable: retrieval rows, answers and every model call's usage are appended to JSON lines in --work; rerun to continue.
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

from memory_stem.benchmarks.longmemeval.run import MemoEmbedder, index_sessions, load, ranking_searcher
from memory_stem.config import DEFAULT_MODEL

K = 5
SYSTEM = "You are a helpful assistant."  # replaces Claude Code's default system prompt; the official setup has none
TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
_lock = Lock()


# ---- official prompts, read from the clone ----
def official_prompts(repo: Path):
    """(reader template, session block template, judge prompt function) from the LongMemEval source.

    Reader: run_generation.py's chain-of-thought template for plain retrieval (no fact expansion), the
    run_generation.sh default. Judge: evaluate_qa.get_anscheck_prompt, compiled alone so openai isn't needed."""
    gen = ast.parse((repo / "src/generation/run_generation.py").read_text())
    consts = [n.value for n in ast.walk(gen) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    reader = [c for c in consts if c.startswith("I will give you several history chats between you and a user. Please answer")
              and c.endswith("Answer (step by step):")]
    session = [c for c in consts if c.startswith("\n### Session {}:\nSession Date: {}")]
    if len(reader) != 1 or not session:
        raise SystemExit("unexpected run_generation.py; check out the LongMemEval commit given in README.md")
    ev = ast.parse((repo / "src/evaluation/evaluate_qa.py").read_text())
    fn = next(n for n in ev.body if isinstance(n, ast.FunctionDef) and n.name == "get_anscheck_prompt")
    ns: dict = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "evaluate_qa.py", "exec"), ns)  # noqa: S102 the official judge, from the clone the caller passed
    return reader[0], session[0], ns["get_anscheck_prompt"]


def reader_prompt(entry, top: list[int], tmpl: str, block: str) -> str:
    """run_generation.prepare_prompt for flat-session retrieval, json history, both roles, has_answer dropped."""
    chunks = [(entry["haystack_dates"][i], [{k: v for k, v in t.items() if k != "has_answer"} for t in entry["haystack_sessions"][i]])
              for i in top[:K]]
    chunks.sort(key=lambda x: x[0])  # by session date, as upstream does
    history = "".join(block.format(n + 1, date, "\n" + json.dumps(sess)) for n, (date, sess) in enumerate(chunks))
    return tmpl.format(history, entry["question_date"], entry["question"])


# ---- I/O ----
def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()] if path.exists() else []


def append(path: Path, row: dict) -> None:
    with _lock, path.open("a") as f:
        f.write(json.dumps(row) + "\n")


# ---- steps ----
def retrieve(data: list[dict], work: Path, model_cache: Path) -> dict[str, dict]:
    out = work / "retrieval.jsonl"
    have = {r["question_id"]: r for r in rows(out)}
    todo = [e for e in data if e["question_id"] not in have]
    if todo:
        emb, t0 = MemoEmbedder(DEFAULT_MODEL, model_cache), time.time()
        for n, e in enumerate(todo):
            texts = [" ".join(t["content"] for t in s if t["role"] == "user").strip() or "(empty session)" for s in e["haystack_sessions"]]
            with tempfile.TemporaryDirectory() as tmp:
                s, idx, _ = index_sessions(texts, e["haystack_dates"], emb, Path(tmp), model_cache)
                top = [int(h.id[1:]) for h in ranking_searcher(s, idx, emb).search(e["question"], K)]
                idx._db.close()
            ids, gold = e["haystack_session_ids"], set(e["answer_session_ids"])
            got = {ids[i] for i in top}
            have[e["question_id"]] = r = {"question_id": e["question_id"], "top": top, "any_hit": bool(gold & got), "all_hit": gold <= got}
            append(out, r)
            if n % 50 == 0:
                print(f"retrieval {n + 1}/{len(todo)} {time.time() - t0:.0f}s", flush=True)
    return have


def claude(prompt: str, role: str, qid: str, a) -> str:
    cmd = [a.claude, "-p", "--model", a.model, "--system-prompt", SYSTEM, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
           "--disable-slash-commands", "--no-session-persistence", "--output-format", "json"]
    env = {**os.environ, "MAX_THINKING_TOKENS": "0"}
    cwd = a.work / "cwd"  # empty folder: no project CLAUDE.md
    cwd.mkdir(exist_ok=True)
    for attempt in range(4):
        t0 = time.time()
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd, env=env, timeout=600)  # noqa: S603 fixed argv
        try:
            j = json.loads(p.stdout)
        except json.JSONDecodeError:
            j = {"is_error": True, "result": (p.stdout + p.stderr)[-300:]}
        u = j.get("usage") or {}
        append(a.work / "calls.jsonl", {"question_id": qid, "role": role, "attempt": attempt, "wall_s": round(time.time() - t0, 2),
                                        "is_error": bool(j.get("is_error")), **{k: u.get(k, 0) for k in TOKENS},
                                        "thinking_tokens": (u.get("output_tokens_details") or {}).get("thinking_tokens", 0),
                                        "cost_usd": j.get("total_cost_usd", 0), "models": sorted(j.get("modelUsage") or {})})
        if not j.get("is_error") and isinstance(j.get("result"), str):
            return j["result"]
        time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"{role} failed for {qid}: {j.get('result')}")


def answer(entry, top: list[int], prompts, a) -> None:
    tmpl, block, judge = prompts
    qid, abstention = entry["question_id"], "_abs" in entry["question_id"]
    hyp = claude(reader_prompt(entry, top, tmpl, block), "reader", qid, a)
    verdict = claude(judge(entry["question_type"], entry["question"], entry["answer"], hyp, abstention=abstention), "grader", qid, a)
    append(a.work / "results.jsonl", {"question_id": qid, "question_type": entry["question_type"], "abstention": abstention,
                                      "hypothesis": hyp, "verdict": verdict, "label": "yes" in verdict.strip().lower()})  # upstream's rule


# ---- report ----
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p = k / n
    c, h = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / (1 + z * z / n), (c + h) / (1 + z * z / n)


def report(work: Path, ret: dict[str, dict]) -> None:
    res = list({r["question_id"]: r for r in rows(work / "results.jsonl")}.values())
    if not res:
        return
    by = defaultdict(list)
    for r in res:
        by[r["question_type"]].append(r["label"])
        if r["abstention"]:
            by["(abstention, all types)"].append(r["label"])
    print("\n| question_type | n | accuracy | 95% CI (Wilson) |\n|---|---|---|---|")
    for name, v in [("overall", [r["label"] for r in res]), *sorted(by.items())]:
        lo, hi = wilson(sum(v), len(v))
        print(f"| {name} | {len(v)} | {sum(v) / len(v):.1%} | {lo:.1%}-{hi:.1%} |")
    for flag, name in ((True, "all answer sessions in top 5"), (False, "an answer session missing")):
        v = [r["label"] for r in res if not r["abstention"] and ret[r["question_id"]]["all_hit"] == flag]
        print(f"{name}: {sum(v)}/{len(v)} correct")
    calls = rows(work / "calls.jsonl")
    total = sum(c[k] for c in calls for k in TOKENS)
    print(f"{len(calls)} model calls, {total:,} tokens ({total / len(res):,.0f} per question), "
          f"{sum(c['is_error'] for c in calls)} failed calls, models {sorted({m for c in calls for m in c['models']})}")


def main() -> None:
    ap = argparse.ArgumentParser(description="LongMemEval-S QA: Memory Stem ranking, official reader and judge prompts, claude -p.")
    ap.add_argument("--longmemeval", type=Path, required=True, help="a clone of github.com/xiaowu0162/LongMemEval")
    ap.add_argument("--work", type=Path, default=Path.home() / ".cache" / "longmemeval" / "qa", help="resumable output folder")
    ap.add_argument("--data-dir", type=Path, default=Path.home() / ".cache" / "longmemeval")
    ap.add_argument("--model-cache", type=Path, default=Path.home() / ".cache" / "fastembed")
    ap.add_argument("--model", default="sonnet", help="reader and grader model for claude -p")
    ap.add_argument("--claude", default=shutil.which("claude") or "claude", help="path to the claude CLI")
    ap.add_argument("--concurrency", type=int, choices=(1, 2), default=2)
    ap.add_argument("--limit", type=int, default=0, help="first N questions only (smoke test)")
    ap.add_argument("--retrieve-only", action="store_true", help="rank sessions, make no model calls")
    a = ap.parse_args()
    prompts = official_prompts(a.longmemeval)
    a.work.mkdir(parents=True, exist_ok=True)
    data = load("s", a.data_dir)[: a.limit or None]
    ret = retrieve(data, a.work, a.model_cache)
    if not a.retrieve_only:
        done = {r["question_id"] for r in rows(a.work / "results.jsonl")}
        todo = [e for e in data if e["question_id"] not in done]
        print(f"answering {len(todo)} ({len(done)} already done)", flush=True)
        failed = 0
        with ThreadPoolExecutor(a.concurrency) as ex:
            for fut in [ex.submit(answer, e, ret[e["question_id"]]["top"], prompts, a) for e in todo]:
                try:
                    fut.result()
                except RuntimeError as err:
                    failed += 1
                    print(err, flush=True)
        if failed:
            print(f"{failed} questions failed; rerun to retry them")
    report(a.work, ret)


if __name__ == "__main__":
    main()
