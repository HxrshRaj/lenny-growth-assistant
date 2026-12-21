"""Retrieval + faithfulness eval over eval/questions.yaml.

    cd apps/api
    python ../eval/run_eval.py --name bge-small            # retrieval only (no LLM)
    python ../eval/run_eval.py --name bge-small --faithfulness   # + answer + LLM judge

Retrieval: for each question, embed it with the configured model (same code path as
the API), take the top 10 chunks by cosine similarity, and record the rank of the
first chunk from a relevant episode. Reports episode-level recall@1/3/5/10 and MRR@10.

Faithfulness (needs a working MODEL_PROVIDER): generate the app's real QA answer from
the top RETRIEVAL_TOP_K chunks, then ask the same provider to judge, claim by claim,
whether the answer is supported by those excerpts. Score = supported / total claims.
An LLM judge is noisy and lenient; read it as a rough signal, not ground truth.

--rescore <name> recomputes the retrieval metrics of an earlier results file against
the current labels in questions.yaml, using the ranked top-10 episodes it stored (exact
for k <= 10; no re-embedding needed).

Writes eval/results/<name>.json with every per-question result, so numbers in the
README can be traced back to a file.
"""
import argparse
import json
import re
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "apps" / "api"))

from sqlalchemy import func, select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models_retrieval import Chunk  # noqa: E402
from app.services.embeddings import embed_query  # noqa: E402

KS = (1, 3, 5, 10)

JUDGE_SYSTEM = """You check whether an answer is supported by source excerpts. Split the ANSWER \
into its distinct factual claims (ignore filler and statements that the sources don't cover the \
question). For each claim decide if the EXCERPTS support it. Reply with JSON only: \
{"claims": [{"claim": "...", "supported": true|false}]}"""


def first_relevant_rank(db, question: str, relevant: set[str], depth: int = 10) -> tuple[int | None, list[str]]:
    vec = embed_query(question)
    distance = Chunk.embedding.cosine_distance(vec)
    rows = db.execute(select(Chunk.episode_slug).order_by(distance).limit(depth)).all()
    episodes = [r[0] for r in rows]
    for rank, ep in enumerate(episodes, start=1):
        if ep in relevant:
            return rank, episodes
    return None, episodes


def judge(answer: str, context: str, settings) -> dict:
    from app.services.llm import complete

    prompt = f"EXCERPTS:\n{context}\n\nANSWER:\n{answer}"
    res = complete(JUDGE_SYSTEM, [{"role": "user", "content": prompt}], settings, max_tokens=2000)
    m = re.search(r"\{[\s\S]*\}", res.text)
    claims = json.loads(m.group(0)).get("claims", []) if m else []
    supported = sum(1 for c in claims if c.get("supported"))
    return {"claims": claims, "supported": supported, "total": len(claims)}


def summarize(results: list[dict]) -> dict:
    n = len(results)
    summary = {f"recall@{k}": round(sum(1 for r in results if r["rank"] and r["rank"] <= k) / n, 3) for k in KS}
    summary["mrr@10"] = round(sum(1 / r["rank"] for r in results if r["rank"]) / n, 3)
    return summary


def rescore(name: str) -> int:
    dest = ROOT / "results" / f"{name}.json"
    data = json.loads(dest.read_text("utf-8"))
    labels = {q["id"]: q for q in yaml.safe_load((ROOT / "questions.yaml").read_text("utf-8"))["questions"]}
    for r in data["results"]:
        r["relevant"] = labels[r["id"]]["relevant"]
        r["rank"] = next((i for i, ep in enumerate(r["top10"], start=1) if ep in set(r["relevant"])), None)
    data["summary"] = {**data["summary"], **summarize(data["results"])}
    data["rescored_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    dest.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(json.dumps(data["summary"], indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", help="label for the results file, e.g. minilm-baseline")
    ap.add_argument("--rescore", metavar="NAME", help="re-label an existing results file (no DB needed)")
    ap.add_argument("--faithfulness", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--sleep", type=float, default=4.0, help="seconds between LLM calls (free-tier RPM)")
    args = ap.parse_args()
    if args.rescore:
        return rescore(args.rescore)
    if not args.name:
        ap.error("--name is required")

    settings = get_settings()
    questions = yaml.safe_load((ROOT / "questions.yaml").read_text("utf-8"))["questions"][: args.limit]
    results = []
    with SessionLocal() as db:
        n_chunks = db.scalar(select(func.count()).select_from(Chunk))
        n_episodes = db.scalar(select(func.count(func.distinct(Chunk.episode_slug))))
        if not n_chunks:
            print("No chunks in the database: run ingestion first.", file=sys.stderr)
            return 2
        t0 = time.monotonic()
        for q in questions:
            rank, top = first_relevant_rank(db, q["question"], set(q["relevant"]))
            row = {"id": q["id"], "question": q["question"], "relevant": q["relevant"], "rank": rank, "top10": top}
            if args.faithfulness:
                from app.services.agent import run_turn
                from app.services.context import format_context_block
                from app.services.retrieval import retrieve

                turn = run_turn(db, q["question"], [])
                row["answer"] = turn.content
                row["answer_error"] = turn.error
                if turn.error is None:
                    time.sleep(args.sleep)
                    ctx = format_context_block(retrieve(db, q["question"]))
                    try:
                        row["judge"] = judge(turn.content, ctx, settings)
                    except Exception as e:  # noqa: BLE001 -- record and continue
                        row["judge_error"] = str(e)
                    time.sleep(args.sleep)
            results.append(row)
            print(f"{q['id']}: rank={rank}")
        elapsed = time.monotonic() - t0

    n = len(results)
    summary = summarize(results)
    judged = [r["judge"] for r in results if r.get("judge") and r["judge"]["total"]]
    if args.faithfulness:
        summary["faithfulness_mean"] = (
            round(statistics.mean(j["supported"] / j["total"] for j in judged), 3) if judged else None
        )
        summary["faithfulness_judged"] = len(judged)
        summary["answer_errors"] = sum(1 for r in results if r.get("answer_error"))

    out = {
        "name": args.name,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "embedding": f"{settings.embedding_backend}:{settings.embedding_model}",
        "model_provider": settings.model_provider if args.faithfulness else None,
        "corpus": {"chunks": n_chunks, "episodes": n_episodes},
        "questions": n,
        "seconds": round(elapsed, 1),
        "summary": summary,
        "results": results,
    }
    dest = ROOT / "results" / f"{args.name}.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(json.dumps({k: out[k] for k in ("name", "embedding", "corpus", "questions", "summary")}, indent=1))
    print(f"-> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
