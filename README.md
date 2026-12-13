# Nexus — Multimodal RAG

A zero-cost multimodal RAG system that ingests technical PDFs, extracts text and engineering diagrams, indexes them for semantic search, and answers questions using both text context and visual understanding via a Vision-Language Model. Includes on-demand PDF summaries, a summary chat feature, and an Assisted Reading page for studying PDFs with AI explanations.

## How It Works

1. **Extraction** — PDFs are parsed with `pymupdf` to extract text per page (chunked with overlap) and embedded images as JPGs. Multiple PDFs are extracted in parallel.
2. **Indexing** — Each image is sent to a Vision-Language Model (Qwen3-VL) to generate a descriptive text summary. Both text chunks and image summaries are embedded with `BAAI/bge-small-en-v1.5` and indexed in ChromaDB. VLM calls are TPM-rate-limited and retried with exponential backoff.
3. **Retrieval** — User query is embedded and matched against ChromaDB. Top-K results are resolved to their raw text/images via the document store.
4. **Generation** — Retrieved text context + base64 images are sent to Qwen3-VL for a streamed answer.

```
[PDF] → pymupdf (parallel) → Text + Images
                              ↓
              Qwen-VL summarizes images (TPM-limited)
                              ↓
         bge-small embeds text + summaries (cached model)
                              ↓
            ChromaDB indexes with UUIDs
                              ↓
         Query → Retrieve top-K → VLM answer (streamed)
```

## Tech Stack

| Component | Technology |
|---|---|
| PDF Parsing | `pymupdf` (fitz) |
| Vector Database | ChromaDB (local persistent) |
| Embedding Model | `BAAI/bge-small-en-v1.5` via `sentence-transformers` |
| Vision-Language Model | `Qwen/Qwen3-VL-8B-Instruct` via SiliconFlow |
| Backend | FastAPI + uvicorn |
| Frontend | React 18 + Vite + TypeScript + TailwindCSS |

## Features

### Chatbot (`/`)
- SSE streaming RAG chat with context from active PDFs
- Toggle which PDFs are active for retrieval
- Retrieved images displayed inline for transparency

### Summaries (`/summaries`)
- Generate structured markdown summaries of any uploaded PDF
- Customize focus areas and instructions
- Chat with the summary for follow-up questions
- Regenerate summaries with feedback

### Assisted Reader (`/viewer`)
- PDF.js renders PDF pages with transparent text layer overlay
- **Text mode**: highlight text → auto-streams VLM explanation
- **Box mode**: draw a bounding box on the canvas → crops region → sends to VLM
- Multiple simultaneous selections with persistent box overlays
- Collapsible explanation cards with meaningful labels
- Zoom controls (50%–300%)

## Setup

### Prerequisites

- Python 3.12+
- Node.js 18+
- `poppler` and `tesseract` for PDF/image processing:
  ```bash
  brew install poppler tesseract
  ```

### Backend

```bash
git clone <repo-url>
cd nexus
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Frontend

```bash
cd frontend
npm install
```

### API Key

1. Sign up at [SiliconFlow](https://cloud.siliconflow.com/)
2. Create an API key under **API Keys**
3. Add it to `.env`:
   ```
   SILICONFLOW_API_KEY=sk-your-key-here
   ```

### Sample Data

Place technical PDFs in `data/`. A sample Arduino Uno datasheet can be downloaded:
```bash
mkdir -p data
curl -L -o data/sample_manual.pdf "https://docs.arduino.cc/resources/datasheets/A000066-datasheet.pdf"
```

## Usage

### Start the backend

```bash
source venv/bin/activate
uvicorn api.main:app --reload --port 8000
```

### Start the frontend

```bash
cd frontend
npm run dev
```

The app will be available at `http://localhost:5173`.

### Upload PDFs

Upload PDFs through the web UI or API:
- **Web UI**: Use the upload button on the Chatbot or Summaries page
- **API**: `POST /api/upload` with multipart files — auto-extracts and indexes

PDFs can also be managed via API:
- `GET /api/pdfs` — list all PDFs in the registry
- `DELETE /api/pdfs/{name}` — remove a PDF
- `PATCH /api/pdfs/{name}` — toggle active/inactive
- `POST /api/rebuild` — full rebuild of the ChromaDB index

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/pdfs` | List PDF registry |
| `POST` | `/api/upload` | Upload + auto-ingest PDFs |
| `DELETE` | `/api/pdfs/{name}` | Remove a PDF |
| `PATCH` | `/api/pdfs/{name}` | Toggle active state |
| `POST` | `/api/rebuild` | Full index rebuild |
| `POST` | `/api/chat` | SSE streaming RAG chat |
| `GET` | `/api/summaries` | List summaries |
| `POST` | `/api/summaries/generate` | Generate a summary |
| `GET` | `/api/summaries/{name}` | Get summary markdown |
| `DELETE` | `/api/summaries/{name}` | Delete a summary |
| `POST` | `/api/summaries/chat` | SSE streaming summary chat |
| `POST` | `/api/summaries/feedback` | Regenerate with feedback |
| `POST` | `/api/explain` | SSE streaming explanation (text or image) |
| `GET` | `/api/pdf-file/{name}` | Serve raw PDF file |
| `GET` | `/api/images/{filename}` | Serve extracted image |

## Project Structure

```
nexus/
├── api/
│   └── main.py              # FastAPI app — all endpoints
├── src/
│   ├── config.py            # Central config (paths, models, API settings)
│   ├── extract.py           # Phase 1: PDF → text + images (parallel extraction)
│   ├── index.py             # Phase 2: VLM summaries + embeddings → ChromaDB (TPM-limited)
│   ├── retrieve.py          # Phase 3: Query → retrieval → multimodal answer
│   ├── summarize.py         # PDF summary generation + summary chat
│   └── explain.py           # On-demand VLM explanations for Assisted Reader
├── frontend/
│   ├── package.json
│   ├── vite.config.ts       # Vite + proxy /api → localhost:8000
│   └── src/
│       ├── App.tsx          # Routes: / (Chatbot), /summaries, /viewer (AssistedReader)
│       ├── api/client.ts    # All API calls + SSE streaming helpers
│       ├── components/
│       │   ├── NavRail.tsx       # Left icon navigation
│       │   ├── LeftSidebar.tsx   # PDF list + upload
│       │   └── RightSidebar.tsx  # Context panel
│       └── pages/
│           ├── Chatbot.tsx       # RAG chat interface
│           ├── Summaries.tsx     # Summary generation + chat
│           └── AssistedReader.tsx  # PDF.js viewer + text/box selection + streaming explanations
├── eval/
│   ├── questions.jsonl      # 50-question eval set (text_factual, cross_page, diagram, unanswerable)
│   ├── run_eval.py          # Eval harness: retrieval metrics + VLM generation + LLM-as-judge
│   ├── report.md            # Auto-generated eval report (from results/raw.jsonl)
│   ├── README.md            # Reproduction guide
│   └── results/
│       └── raw.jsonl        # Per-question audit log (auto-generated)
├── app.py                   # Legacy Streamlit app (deprecated)
├── data/                    # Input PDFs
├── extracted_images/        # Extracted diagram JPGs (auto-generated)
├── chroma_db/               # ChromaDB persistent storage (auto-generated)
├── document_store.json      # UUID → content mapping (auto-generated)
├── pdf_registry.json        # PDF registry (auto-generated)
├── summaries/               # Generated markdown summaries (auto-generated)
├── requirements.txt
└── .env                     # API key (gitignored)
```

## Evaluation

Retrieval quality is measured by `eval/run_eval.py` over a fixed 50-question set (`eval/questions.jsonl`) spanning 4 public PDFs. See [`eval/README.md`](eval/README.md) for the full reproduction guide and [`eval/report.md`](eval/report.md) for the latest generated report.

Latest run (`--retrieval-only`, deterministic, $0.00):

| Metric | Value | n |
|---|---|---|
| **Recall@3** | 0.857 (85.7%) | 42 |
| **Recall@5** | 0.929 (92.9%) | 42 |
| **Recall@10** | 0.952 (95.2%) | 42 |
| **MRR@10** | 0.806 | 42 |
| **Diagram Recall@5** (exact `image_id` match) | 0.900 (90.0%) | 10 |
| **Retrieval latency p50** | 20.0 ms | 50 |
| **Retrieval latency p95** | 40.7 ms | 50 |

Generation & LLM-as-judge metrics are currently `n/a (skipped: --retrieval-only)` — run `python eval/run_eval.py` without the flag for the full VLM generation + judge pass.

## Performance

- **Parallel extraction**: Multiple PDFs extracted simultaneously (4 workers)
- **TPM-aware rate limiting**: VLM image summarization respects SiliconFlow's 40k TPM limit with a sliding-window rate limiter (target: 35k TPM)
- **Retry with backoff**: Failed VLM calls retried up to 3 times (1s, 2s, 4s)
- **Cached embedding model**: `SentenceTransformer` loaded once and reused across calls

## Cost

The entire pipeline runs at **$0**:
- Embeddings run locally via `sentence-transformers`
- ChromaDB runs locally (no cloud vector DB)
- SiliconFlow offers a free tier for Qwen-VL inference
