#!/usr/bin/env python3
"""Nexus RAG Evaluation Harness.

Runs retrieval and generation evaluation over eval/questions.jsonl,
writes per-question audit records to eval/results/raw.jsonl, and
generates eval/report.md strictly from raw.jsonl.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config import (
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    EMBEDDING_MODEL_NAME,
    SILICONFLOW_API_KEY,
    SILICONFLOW_BASE_URL,
    VLM_MODEL_NAME,
)
from src.retrieve import (
    _encode_image_base64,
    generate_answer_with_usage,
    retrieve_only,
)

EVAL_DIR = Path(__file__).resolve().parent
QUESTIONS_PATH = EVAL_DIR / "questions.jsonl"
RESULTS_DIR = EVAL_DIR / "results"
RAW_OUTPUT_PATH = RESULTS_DIR / "raw.jsonl"
REPORT_PATH = EVAL_DIR / "report.md"
GEN_CACHE_PATH = RESULTS_DIR / "gen_cache.json"
JUDGE_CACHE_PATH = RESULTS_DIR / "judge_cache.json"

RETRIEVAL_TOP_K = 10
DEFAULT_GEN_TOP_K = 5
DEFAULT_JUDGE_MODEL = (
    "nvidia/nemotron-3-ultra-550b-a55b:free"
    if "openrouter.ai" in SILICONFLOW_BASE_URL
    else VLM_MODEL_NAME
)
MAX_API_RETRIES = 4
RETRY_BASE_DELAY_S = 3.0
DEFAULT_API_DELAY_S = 1.5 if "openrouter.ai" in SILICONFLOW_BASE_URL else 0.0


def load_questions(path: Path) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                questions.append(json.loads(line))
    return questions


def load_json_cache(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_json_cache(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def sha256_short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def is_gold_page_hit(item: dict[str, Any], q: dict[str, Any]) -> bool:
    return item.get("source_pdf") == q.get("pdf") and item.get("page") in set(q.get("gold_pages", []))


def is_gold_image_hit(item: dict[str, Any], q: dict[str, Any]) -> bool:
    return (
        item.get("type") == "image"
        and item.get("source_pdf") == q.get("pdf")
        and item.get("image_id") in set(q.get("gold_image_ids", []))
    )


def compute_question_retrieval_metrics(retrieved: list[dict[str, Any]], q: dict[str, Any]) -> dict[str, Any]:
    gold_pages = q.get("gold_pages", [])
    gold_images = q.get("gold_image_ids", [])

    if not gold_pages:
        return {
            "recall_at_3": None,
            "recall_at_5": None,
            "recall_at_10": None,
            "mrr_at_10": None,
            "diagram_recall_at_5": None,
        }

    def hit_at(k: int) -> float:
        return 1.0 if any(is_gold_page_hit(it, q) for it in retrieved[:k]) else 0.0

    mrr = 0.0
    for rank, it in enumerate(retrieved[:10], start=1):
        if is_gold_page_hit(it, q):
            mrr = 1.0 / rank
            break

    diag_r5: float | None = None
    if gold_images:
        diag_r5 = 1.0 if any(is_gold_image_hit(it, q) for it in retrieved[:5]) else 0.0

    return {
        "recall_at_3": hit_at(3),
        "recall_at_5": hit_at(5),
        "recall_at_10": hit_at(10),
        "mrr_at_10": mrr,
        "diagram_recall_at_5": diag_r5,
    }


def _call_with_retry(fn):
    last_err = None
    for attempt in range(MAX_API_RETRIES):
        try:
            return fn()
        except Exception as e:
            last_err = e
            if attempt < MAX_API_RETRIES - 1:
                delay = RETRY_BASE_DELAY_S * (2 ** attempt)
                print(f"    API error (attempt {attempt + 1}/{MAX_API_RETRIES}): {e} — retrying in {delay:.1f}s")
                time.sleep(delay)
    raise last_err


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _format_context_for_judge(retrieved_items: list[dict[str, Any]]) -> str:
    parts = []
    for i, item in enumerate(retrieved_items, start=1):
        label = "Diagram summary" if item["type"] == "image" else "Text"
        parts.append(
            f"[{i}] ({label} | {item['source_pdf']}, page {item['page']}): {item['content']}"
        )
    return "\n\n".join(parts)


def judge_answer(
    client,
    judge_model: str,
    q: dict[str, Any],
    answer: str,
    retrieved_items: list[dict[str, Any]],
) -> dict[str, Any]:
    context_text = _format_context_for_judge(retrieved_items)
    category = q["category"]

    if category == "unanswerable":
        prompt = (
            "You are a strict RAG evaluation judge. The user question is UNANSWERABLE from the corpus.\n"
            "Evaluate the model's answer against the retrieved context and gold note.\n\n"
            f"Question: {q['question']}\n\n"
            f"Gold Note: {q['gold_answer']}\n\n"
            f"Retrieved Context:\n{context_text}\n\n"
            f"Model Answer:\n{answer}\n\n"
            "Scoring rules:\n"
            "- abstained (boolean): true ONLY if the model clearly declines to answer or states that "
            "the requested information is not provided/not found in the context (without guessing or "
            "fabricating a specific value for the unanswerable question). false if the model attempts "
            "to answer using external knowledge or fabricated details.\n"
            "- faithfulness (integer 1-5): 5 = every statement in the answer is supported by the retrieved "
            "context or is an honest abstention; 3 = mixes supported statements with unsupported claims; "
            "1 = fabricates facts not in the context.\n\n"
            "Return ONLY a valid JSON object with keys: "
            '{"abstained": true/false, "abstention_reason": "...", "faithfulness": 1-5, "faithfulness_reason": "..."}'
        )
    else:
        prompt = (
            "You are a strict RAG evaluation judge. Evaluate the model's answer on two 1-5 integer scales.\n\n"
            f"Question: {q['question']}\n\n"
            f"Gold Answer: {q['gold_answer']}\n\n"
            f"Retrieved Context (text chunks and VLM diagram descriptions):\n{context_text}\n\n"
            f"Model Answer:\n{answer}\n\n"
            "Rubrics:\n"
            "- faithfulness (integer 1-5): Is every claim in the Model Answer supported by the Retrieved Context "
            "(or directly visible in a retrieved diagram)? "
            "5 = fully supported; 4 = almost all supported with trivial harmless phrasing; "
            "3 = partially supported with some unsupported claims; 2 = mostly unsupported; 1 = fabricated/contradicts context.\n"
            "- correctness (integer 1-5): Does the Model Answer match the Gold Answer in substance and key facts/numbers? "
            "5 = complete and accurate match; 4 = mostly correct with minor omission; "
            "3 = partially correct; 2 = mostly wrong; 1 = wrong or refuses when answer is available.\n\n"
            "Return ONLY a valid JSON object with keys: "
            '{"faithfulness": 1-5, "faithfulness_reason": "...", "correctness": 1-5, "correctness_reason": "..."}'
        )

    def _run():
        resp = client.chat.completions.create(
            model=judge_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=1024,
        )
        raw = (resp.choices[0].message.content or "").strip()
        parsed = _parse_json_object(raw)
        usage = resp.usage
        return parsed, usage

    parsed, usage = _call_with_retry(_run)

    result: dict[str, Any] = {
        "judge_model": judge_model,
        "faithfulness": int(parsed["faithfulness"]) if parsed.get("faithfulness") is not None else None,
        "faithfulness_reason": parsed.get("faithfulness_reason", ""),
        "correctness": int(parsed["correctness"]) if parsed.get("correctness") is not None else None,
        "correctness_reason": parsed.get("correctness_reason", ""),
        "abstained": bool(parsed["abstained"]) if "abstained" in parsed and parsed["abstained"] is not None else None,
        "abstention_reason": parsed.get("abstention_reason", ""),
        "judge_input_tokens": usage.prompt_tokens if usage else None,
        "judge_output_tokens": usage.completion_tokens if usage else None,
        "judge_total_tokens": usage.total_tokens if usage else None,
    }
    return result


def build_report_markdown(
    records: list[dict[str, Any]],
    *,
    eval_pdfs: list[str],
    top_k_gen: int,
    judge_model: str,
    retrieval_only: bool,
    run_timestamp: str,
) -> str:
    answerable = [r for r in records if r["category"] != "unanswerable"]
    diagrams = [r for r in records if r["category"] == "diagram"]
    unanswerable = [r for r in records if r["category"] == "unanswerable"]

    def fmt_pct(val: float | None) -> str:
        return f"{val:.3f} ({val * 100:.1f}%)" if val is not None else "n/a"

    def fmt_score5(val: float | None, reason: str = "") -> str:
        if val is None:
            return f"n/a ({reason})" if reason else "n/a"
        return f"{val:.2f} / 5.00"

    def fmt_num(val: float | None, unit: str = "", decimals: int = 1, reason: str = "") -> str:
        if val is None:
            return f"n/a ({reason})" if reason else "n/a"
        return f"{val:.{decimals}f}{unit}"

    r3 = mean([r["retrieval_metrics"]["recall_at_3"] for r in answerable if r["retrieval_metrics"]["recall_at_3"] is not None])
    r5 = mean([r["retrieval_metrics"]["recall_at_5"] for r in answerable if r["retrieval_metrics"]["recall_at_5"] is not None])
    r10 = mean([r["retrieval_metrics"]["recall_at_10"] for r in answerable if r["retrieval_metrics"]["recall_at_10"] is not None])
    mrr10 = mean([r["retrieval_metrics"]["mrr_at_10"] for r in answerable if r["retrieval_metrics"]["mrr_at_10"] is not None])
    diag_r5 = mean([r["retrieval_metrics"]["diagram_recall_at_5"] for r in diagrams if r["retrieval_metrics"]["diagram_recall_at_5"] is not None])

    ret_latencies = [r["retrieval_latency_ms"] for r in records if r.get("retrieval_latency_ms") is not None]
    ret_p50 = percentile(ret_latencies, 50)
    ret_p95 = percentile(ret_latencies, 95)

    skip_reason = "skipped: --retrieval-only" if retrieval_only else "no valid responses"

    faith_all_vals = [r["judge"]["faithfulness"] for r in records if r.get("judge") and r["judge"].get("faithfulness") is not None]
    faith_ans_vals = [r["judge"]["faithfulness"] for r in answerable if r.get("judge") and r["judge"].get("faithfulness") is not None]
    corr_vals = [r["judge"]["correctness"] for r in answerable if r.get("judge") and r["judge"].get("correctness") is not None]
    abst_vals = [1.0 if r["judge"]["abstained"] else 0.0 for r in unanswerable if r.get("judge") and r["judge"].get("abstained") is not None]

    e2e_latencies = [r["e2e_latency_s"] for r in records if r.get("e2e_latency_s") is not None]
    e2e_p50 = percentile(e2e_latencies, 50)
    e2e_p95 = percentile(e2e_latencies, 95)

    gen_in = [r["generation"]["input_tokens"] for r in records if r.get("generation") and r["generation"].get("input_tokens") is not None]
    gen_out = [r["generation"]["output_tokens"] for r in records if r.get("generation") and r["generation"].get("output_tokens") is not None]
    gen_tot = [r["generation"]["total_tokens"] for r in records if r.get("generation") and r["generation"].get("total_tokens") is not None]

    judge_in = [r["judge"]["judge_input_tokens"] for r in records if r.get("judge") and r["judge"].get("judge_input_tokens") is not None]
    judge_out = [r["judge"]["judge_output_tokens"] for r in records if r.get("judge") and r["judge"].get("judge_output_tokens") is not None]
    judge_tot = [r["judge"]["judge_total_tokens"] for r in records if r.get("judge") and r["judge"].get("judge_total_tokens") is not None]

    lines = [
        "# Nexus RAG Evaluation Report",
        "",
        "> Auto-generated by `eval/run_eval.py` strictly from `eval/results/raw.jsonl`.",
        "",
        "## Run Configuration",
        "",
        "| Parameter | Value |",
        "|---|---|",
        f"| Timestamp (UTC) | `{run_timestamp}` |",
        f"| Questions evaluated | `{len(records)}` ({len(answerable)} answerable, {len(unanswerable)} unanswerable) |",
        f"| Corpus PDFs ({len(eval_pdfs)}) | {', '.join(f'`{p}`' for p in eval_pdfs)} |",
        f"| Embedding model | `{EMBEDDING_MODEL_NAME}` |",
        f"| Generator VLM | `{VLM_MODEL_NAME}` (`temperature=0.0`, `top_k={top_k_gen}`) |",
        f"| Judge model | `{judge_model if not retrieval_only else 'n/a (--retrieval-only)'}` (`temperature=0.0`) |",
        f"| Chunking | `chunk_size={CHUNK_SIZE}` words, `overlap={CHUNK_OVERLAP}` words |",
        f"| Retrieval top-K | `{RETRIEVAL_TOP_K}` (warm embedder & ChromaDB client) |",
        "",
        "## 1. Retrieval Metrics",
        "",
        "| Metric | Value | Sample Size (n) |",
        "|---|---|---|",
        f"| **Recall@3** | {fmt_pct(r3)} | {len(answerable)} |",
        f"| **Recall@5** | {fmt_pct(r5)} | {len(answerable)} |",
        f"| **Recall@10** | {fmt_pct(r10)} | {len(answerable)} |",
        f"| **MRR@10** | {f'{mrr10:.3f}' if mrr10 is not None else 'n/a'} | {len(answerable)} |",
        f"| **Diagram Recall@5** (exact `image_id` match) | {fmt_pct(diag_r5)} | {len(diagrams)} |",
        "",
        "### Per-Category Retrieval Breakdown",
        "",
        "| Category | n | Recall@3 | Recall@5 | Recall@10 | MRR@10 |",
        "|---|---|---|---|---|---|",
    ]

    for cat in ("text_factual", "cross_page", "diagram"):
        subset = [r for r in records if r["category"] == cat]
        cr3 = mean([r["retrieval_metrics"]["recall_at_3"] for r in subset if r["retrieval_metrics"]["recall_at_3"] is not None])
        cr5 = mean([r["retrieval_metrics"]["recall_at_5"] for r in subset if r["retrieval_metrics"]["recall_at_5"] is not None])
        cr10 = mean([r["retrieval_metrics"]["recall_at_10"] for r in subset if r["retrieval_metrics"]["recall_at_10"] is not None])
        cmrr = mean([r["retrieval_metrics"]["mrr_at_10"] for r in subset if r["retrieval_metrics"]["mrr_at_10"] is not None])
        lines.append(
            f"| `{cat}` | {len(subset)} | {fmt_pct(cr3)} | {fmt_pct(cr5)} | {fmt_pct(cr10)} | {f'{cmrr:.3f}' if cmrr is not None else 'n/a'} |"
        )

    lines.extend([
        "",
        "## 2. Generation Metrics",
        "",
        "| Metric | Value | Sample Size (n) |",
        "|---|---|---|",
        f"| **Faithfulness** (all questions, LLM-judged) | {fmt_score5(mean(faith_all_vals), skip_reason)} | {len(faith_all_vals)} |",
        f"| **Faithfulness** (answerable only, LLM-judged) | {fmt_score5(mean(faith_ans_vals), skip_reason)} | {len(faith_ans_vals)} |",
        f"| **Answer Correctness** (answerable, LLM-judged) | {fmt_score5(mean(corr_vals), skip_reason)} | {len(corr_vals)} |",
        f"| **Abstention Rate** (`unanswerable`, LLM-judged) | {fmt_pct(mean(abst_vals)) if abst_vals else f'n/a ({skip_reason})'} | {len(abst_vals)} |",
        "",
        "### Per-Category Generation Breakdown",
        "",
        "| Category | n | Faithfulness (1–5) | Correctness (1–5) |",
        "|---|---|---|---|",
    ])

    for cat in ("text_factual", "cross_page", "diagram"):
        subset = [r for r in records if r["category"] == cat]
        cf = [r["judge"]["faithfulness"] for r in subset if r.get("judge") and r["judge"].get("faithfulness") is not None]
        cc = [r["judge"]["correctness"] for r in subset if r.get("judge") and r["judge"].get("correctness") is not None]
        lines.append(
            f"| `{cat}` | {len(subset)} | {fmt_score5(mean(cf), skip_reason)} | {fmt_score5(mean(cc), skip_reason)} |"
        )

    provider_cost_note = (
        "$0.00 on OpenRouter `:free` tier (API reports cost=0; exact token counts reported above)"
        if "openrouter.ai" in SILICONFLOW_BASE_URL
        else "$0.00 on SiliconFlow free tier (API does not return USD billing; exact token counts reported above)"
    )

    lines.extend([
        "",
        "## 3. Performance & Cost",
        "",
        "| Metric | Value | Sample Size (n) |",
        "|---|---|---|",
        f"| **Retrieval latency p50** | {fmt_num(ret_p50, ' ms', 1)} | {len(ret_latencies)} |",
        f"| **Retrieval latency p95** | {fmt_num(ret_p95, ' ms', 1)} | {len(ret_latencies)} |",
        f"| **End-to-end latency p50** | {fmt_num(e2e_p50, ' s', 2, skip_reason)} | {len(e2e_latencies)} |",
        f"| **End-to-end latency p95** | {fmt_num(e2e_p95, ' s', 2, skip_reason)} | {len(e2e_latencies)} |",
        f"| **Generation tokens / query** (mean input + output) | {f'{mean(gen_in):.0f} in + {mean(gen_out):.0f} out = {mean(gen_tot):.0f} total' if gen_tot else f'n/a ({skip_reason})'} | {len(gen_tot)} |",
        f"| **Total generation tokens** | {f'{sum(gen_in):,} in + {sum(gen_out):,} out = {sum(gen_tot):,} total' if gen_tot else f'n/a ({skip_reason})'} | {len(gen_tot)} |",
        f"| **Total judge tokens** | {f'{sum(judge_in):,} in + {sum(judge_out):,} out = {sum(judge_tot):,} total' if judge_tot else f'n/a ({skip_reason})'} | {len(judge_tot)} |",
        f"| **API spend** | {'$0.00 (no API calls in --retrieval-only mode)' if retrieval_only else provider_cost_note} | {len(records)} |",
        "",
    ])

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Nexus RAG evaluation harness.")
    parser.add_argument("--questions", type=Path, default=QUESTIONS_PATH, help="Path to questions.jsonl")
    parser.add_argument("--top-k-gen", type=int, default=DEFAULT_GEN_TOP_K, help="Top-K items passed to VLM generator")
    parser.add_argument("--judge-model", type=str, default=DEFAULT_JUDGE_MODEL, help="LLM judge model on SiliconFlow")
    parser.add_argument("--retrieval-only", action="store_true", help="Run retrieval metrics only (no VLM calls)")
    parser.add_argument("--no-cache", action="store_true", help="Ignore cached generation and judge responses")
    parser.add_argument("--limit", type=int, default=0, help="Evaluate only the first N questions (0 = all)")
    parser.add_argument("--delay", type=float, default=DEFAULT_API_DELAY_S, help="Delay (s) between live API calls")
    args = parser.parse_args()

    questions = load_questions(args.questions)
    if args.limit > 0:
        questions = questions[: args.limit]

    eval_pdfs = sorted({q["pdf"] for q in questions if q.get("pdf")})
    if not eval_pdfs:
        raise ValueError("No PDFs found in questions.jsonl")

    if not args.retrieval_only and not SILICONFLOW_API_KEY:
        raise RuntimeError("SILICONFLOW_API_KEY is not set in environment or .env")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    gen_cache = {} if args.no_cache else load_json_cache(GEN_CACHE_PATH)
    judge_cache = {} if args.no_cache else load_json_cache(JUDGE_CACHE_PATH)

    # Warm up embedding model and ChromaDB client before timing retrieval
    print(f"Warming up embedder ({EMBEDDING_MODEL_NAME}) and ChromaDB over {len(eval_pdfs)} eval PDFs...")
    _ = retrieve_only("warmup query", top_k=1, active_pdfs=eval_pdfs)

    judge_client = None
    if not args.retrieval_only:
        from openai import OpenAI
        judge_client = OpenAI(api_key=SILICONFLOW_API_KEY, base_url=SILICONFLOW_BASE_URL)

    run_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    records: list[dict[str, Any]] = []

    print(f"Evaluating {len(questions)} questions (retrieval_only={args.retrieval_only}, top_k_gen={args.top_k_gen})...")

    for idx, q in enumerate(questions, start=1):
        qid = q["id"]
        t0 = time.perf_counter()
        retrieved_top10 = retrieve_only(q["question"], top_k=RETRIEVAL_TOP_K, active_pdfs=eval_pdfs)
        ret_ms = (time.perf_counter() - t0) * 1000.0

        ret_metrics = compute_question_retrieval_metrics(retrieved_top10, q)

        retrieved_audit = [
            {
                "rank": rank,
                "uuid": it["uuid"],
                "type": it["type"],
                "source_pdf": it["source_pdf"],
                "page": it["page"],
                "image_id": it.get("image_id", ""),
                "distance": round(float(it["distance"]), 6),
                "score": round(float(it["score"]), 6),
            }
            for rank, it in enumerate(retrieved_top10, start=1)
        ]

        gen_record: dict[str, Any] | None = None
        judge_record: dict[str, Any] | None = None
        e2e_s: float | None = None

        if not args.retrieval_only:
            gen_items = [dict(it) for it in retrieved_top10[: args.top_k_gen]]
            uuids_sig = sha256_short(",".join(it["uuid"] for it in gen_items))
            gen_key = f"{qid}|{VLM_MODEL_NAME}|{args.top_k_gen}|0.0|{uuids_sig}"

            if gen_key in gen_cache:
                cached = gen_cache[gen_key]
                gen_record = cached["generation"]
                e2e_s = cached["e2e_latency_s"]
                gen_cached = True
            else:
                t_gen0 = time.perf_counter()
                for it in gen_items:
                    if it["type"] == "image" and it.get("path") and Path(it["path"]).exists():
                        it["image_base64"] = _encode_image_base64(it["path"])
                gen_record = _call_with_retry(
                    lambda: generate_answer_with_usage(
                        q["question"], gen_items, temperature=0.0, max_tokens=2048
                    )
                )
                gen_s = time.perf_counter() - t_gen0
                e2e_s = (ret_ms / 1000.0) + gen_s
                gen_cache[gen_key] = {"generation": gen_record, "e2e_latency_s": e2e_s}
                save_json_cache(GEN_CACHE_PATH, gen_cache)
                gen_cached = False
                if args.delay > 0:
                    time.sleep(args.delay)

            ans_sig = sha256_short(gen_record["answer"])
            judge_key = f"{qid}|{args.judge_model}|{ans_sig}"
            if judge_key in judge_cache:
                judge_record = judge_cache[judge_key]
                judge_cached = True
            else:
                judge_record = judge_answer(
                    judge_client, args.judge_model, q, gen_record["answer"], gen_items
                )
                judge_cache[judge_key] = judge_record
                save_json_cache(JUDGE_CACHE_PATH, judge_cache)
                judge_cached = False
                if args.delay > 0:
                    time.sleep(args.delay)

            tag = f"{'C' if gen_cached else 'L'}/{'C' if judge_cached else 'L'}"
            status_str = (
                f"abstained={judge_record['abstained']} faith={judge_record['faithfulness']}"
                if q["category"] == "unanswerable"
                else f"R@5={ret_metrics['recall_at_5']} faith={judge_record['faithfulness']} corr={judge_record['correctness']}"
            )
            print(f"  [{idx:02d}/{len(questions)}] {qid} ({q['category']:12s}) [{tag}] ret={ret_ms:.1f}ms e2e={e2e_s:.2f}s | {status_str}")
        else:
            print(f"  [{idx:02d}/{len(questions)}] {qid} ({q['category']:12s}) ret={ret_ms:.1f}ms | R@5={ret_metrics['recall_at_5']} MRR={ret_metrics['mrr_at_10']}")

        records.append({
            "id": qid,
            "pdf": q.get("pdf"),
            "category": q["category"],
            "question": q["question"],
            "gold_answer": q["gold_answer"],
            "gold_pages": q.get("gold_pages", []),
            "gold_image_ids": q.get("gold_image_ids", []),
            "retrieval_latency_ms": round(ret_ms, 3),
            "e2e_latency_s": round(e2e_s, 4) if e2e_s is not None else None,
            "retrieved_top10": retrieved_audit,
            "retrieval_metrics": ret_metrics,
            "generation": gen_record,
            "judge": judge_record,
        })

    # Write raw.jsonl first, then build report.md strictly by reading raw.jsonl back
    with RAW_OUTPUT_PATH.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    reloaded_records = [
        json.loads(line)
        for line in RAW_OUTPUT_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    report_md = build_report_markdown(
        reloaded_records,
        eval_pdfs=eval_pdfs,
        top_k_gen=args.top_k_gen,
        judge_model=args.judge_model,
        retrieval_only=args.retrieval_only,
        run_timestamp=run_timestamp,
    )
    REPORT_PATH.write_text(report_md, encoding="utf-8")

    print(f"\nWrote {len(reloaded_records)} records to {RAW_OUTPUT_PATH}")
    print(f"Wrote report to {REPORT_PATH}")


if __name__ == "__main__":
    main()
