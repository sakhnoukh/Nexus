# Nexus RAG Evaluation

Reproducible evaluation harness for the Nexus multimodal RAG pipeline. Measures retrieval quality (Recall@K, MRR, diagram recall) deterministically for free, and optionally runs full VLM generation + LLM-as-judge scoring.

## Corpus

The evaluation runs against 4 public PDFs placed in `data/`:

| File | Source |
|---|---|
| `LLMAll_en-US_FINAL.pdf` | OWASP Top 10 for LLM Applications 2025 (CC BY-SA 4.0) — <https://genai.owasp.org/resource/owasp-top-10-for-llm-applications-2025/> |
| `arduino_uno_rev3_datasheet.pdf` | Arduino UNO R3 Datasheet — <https://docs.arduino.cc/resources/datasheets/A000066-datasheet.pdf> |
| `attention_is_all_you_need.pdf` | Vaswani et al. (2017), "Attention Is All You Need" — <https://arxiv.org/pdf/1706.03762.pdf> |
| `rag_lewis_2020.pdf` | Lewis et al. (2020), "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks" — <https://arxiv.org/pdf/2005.11401.pdf> |

Download the three direct links with `curl -L`; grab `LLMAll_en-US_FINAL.pdf` from the OWASP resource page.

## Question Set

`eval/questions.jsonl` — 50 committed questions, one JSON object per line:

- **20 `text_factual`** — single-page factual lookups
- **12 `cross_page`** — answers spanning multiple pages
- **10 `diagram`** — questions answered by engineering diagrams / figures
- **8 `unanswerable`** — questions not answerable from the corpus (abstention test)

Schema per line:

```json
{"id": "q001", "pdf": "<filename>", "category": "text_factual", "question": "...", "gold_answer": "...", "gold_pages": [1], "gold_image_ids": []}
```

- `gold_pages` — 1-based page numbers containing the answer (used for Recall@K / MRR)
- `gold_image_ids` — extracted-image IDs (e.g. `attention_is_all_you_need_page4_img1`) for exact diagram-recall matching; empty for non-diagram questions

## Reproduction

### 1. Install & configure

```bash
pip install -r requirements.txt
```

Set one provider key in `.env` (the harness needs it only for the full VLM run; `--retrieval-only` needs no key):

```
SILICONFLOW_API_KEY=sk-...        # SiliconFlow (default: Qwen/Qwen3-VL-8B-Instruct)
# or
OPEN_ROUTER_API=sk-or-...        # OpenRouter (default: nvidia/nemotron-3.5-super-vl:free)
```

Optional overrides: `VLM_BASE_URL`, `VLM_MODEL_NAME`.

### 2. Extract & index the corpus

```bash
python -m src.extract data/LLMAll_en-US_FINAL.pdf
python -m src.extract data/arduino_uno_rev3_datasheet.pdf
python -m src.extract data/attention_is_all_you_need.pdf
python -m src.extract data/rag_lewis_2020.pdf
python -m src.index          # VLM image summaries + embeddings → ChromaDB
```

Other PDFs may coexist in `data/` — retrieval is filtered to the 4 eval PDFs. `python -m src.index` only summarizes images whose `content` is still `null`, so re-indexing reuses existing summaries.

### 3. Retrieval-only eval (deterministic, $0.00, ~10–15 s cold)

```bash
python eval/run_eval.py --retrieval-only
```

Writes `eval/results/raw.jsonl` + `eval/report.md`. No API calls — embeds queries locally with `bge-small-en-v1.5` and queries ChromaDB.

### 4. Full eval (VLM generation + LLM-as-judge, ~100 API calls)

```bash
python eval/run_eval.py
```

For each question: retrieve top-10 → generate an answer from top-5 items (text + base64 images) via the configured VLM → judge faithfulness/correctness (or abstention for `unanswerable`) with an LLM judge.

Useful flags: `--top-k-gen N` (default 5), `--judge-model <id>` (defaults to the generator model on SiliconFlow, `nvidia/nemotron-3-ultra-550b-a55b:free` on OpenRouter), `--delay S` (pacing between API calls, default 1.5 s on OpenRouter), `--limit N` (first N questions), `--no-cache` (ignore caches).

**Incremental caching**: live API responses are cached per question in `eval/results/gen_cache.json` and `eval/results/judge_cache.json` (gitignored via `eval/results/*_cache.json`). If a run is interrupted (e.g. provider rate limit), simply re-run the same command — cached questions are skipped and only missing ones call the API. Cache keys include model name and retrieved-UUID signature, so changing `--top-k-gen`, the VLM model, or the index invalidates only the affected entries.

## Outputs

- `eval/results/raw.jsonl` — per-question audit log: retrieved top-10 with ranks/distances, retrieval metrics, generation answer + token usage, judge scores + reasons, latencies
- `eval/report.md` — auto-generated **strictly by re-reading `raw.jsonl`**: retrieval metrics (Recall@3/5/10, MRR@10, Diagram Recall@5), generation metrics (faithfulness, correctness, abstention), per-category breakdowns, latency percentiles, and token totals

## Runtime, Reproducibility & Cost

- **Retrieval-only**: ~10–15 s cold (model load), ~1–2 s warm per query batch; **$0.00**; fully deterministic — identical metrics across runs (0.0% retrieval drift observed).
- **Full run**: ~100 VLM calls (50 generation + 50 judge), ~5–10 min depending on provider rate limits. $0.00 on free-tier endpoints (e.g. OpenRouter `:free` models — note the ~50 free requests/day account cap) or billed per provider token rates; exact token totals are logged in `report.md`.
