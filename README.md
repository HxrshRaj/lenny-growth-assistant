# Lenny Growth Assistant

Ask product and growth questions and get answers grounded **only** in the 303
[Lenny's Podcast transcripts](https://github.com/ChatPRD/lennys-podcast-transcripts),
with each source linked to the exact moment on YouTube. Answers stream in as they are
written. It can also write a Ship 30 for 30 essay or a Markdown/HTML artifact from
the same sources.

**Live:** https://lenny-growth-assistant-ecru.vercel.app · **API health:**
https://lenny-growth-assistant-ecru.vercel.app/api/health (Vercel proxies `/api` to the
Render free tier, which sleeps when idle: the first request can take about a minute).
Checked on 2026-12-21: health reports `database: ok` and `knowledge_base: ok`, and a
streamed question returned a Gemini answer citing the right episode. No GIF yet.

## Try it in 3 steps

1. Open the app (live link above, or run it locally with `docker compose up`).
2. Click a starter question, such as "How should I price an AI product?".
3. Read the streamed answer, then click **▶ 12:34** on a source to jump to that moment
   in the episode.

## Architecture

```mermaid
flowchart LR
  U[Browser<br/>React + Vite on Vercel] -- "POST /sessions/{id}/messages/stream (SSE)" --> A
  subgraph A[FastAPI on Render free]
    G[per-IP limits<br/>+ answer cache] --> R[intent router]
    R --> E[fastembed<br/>bge-small ONNX]
    E --> V[(Neon Postgres<br/>pgvector, HNSW)]
    R --> L{LLM provider}
  end
  L --> GM[Gemini free tier<br/>default]
  L -.-> OL[Ollama, local]
  L -.-> AN[Anthropic]
  N[n8n workflow] -- "HMAC-signed POST /webhooks/ask" --> A
  I[ingestion/ingest.py<br/>run once] --> V
```

A turn: the rate limit is checked; the question is embedded in-process (no embedding
API); the top 5 chunks come from pgvector; a `sources` event goes to the browser
immediately; then the answer streams as `delta` events, and the saved message (with
citations) arrives last. Identical stand-alone questions are answered from cache.
When Gemini's free quota runs out, the user sees a clear "free model quota reached"
message, and the sources are still shown.

| What's real | What's limited |
|---|---|
| Retrieval over all 303 episodes (17,079 chunks, ~0.1 GB in Postgres) | Free Render instance sleeps after 15 min idle; the first request takes ~1 min (the UI shows a "waking up" notice) |
| Citations with episode, guest and timestamped YouTube link | Rate limits and cache are in memory, so they reset when the instance restarts |
| Streaming answers from Gemini, Ollama or Anthropic | 40 questions per IP per day (configurable) to protect the free LLM quota |
| n8n HMAC webhook (`/webhooks/ask`) | Voice input and the Chroma backend need `requirements-extras.txt` and aren't in the free deploy |

## Retrieval quality (measured)

On a labelled 30-question set ([eval/](eval/README.md)), with the full corpus indexed:

| Embedding | recall@1 | recall@5 | recall@10 | MRR@10 |
|---|---|---|---|---|
| all-MiniLM-L6-v2 (previous, PyTorch) | 0.433 | 0.700 | 0.767 | 0.551 |
| bge-small-en-v1.5 (current, ONNX) | 0.500 | 0.667 | 0.700 | 0.573 |

These are about equal: with 30 questions, one question is worth 0.033. The switch
was made for memory: peak API memory was 291 MB with fastembed vs 504 MB with PyTorch,
measured locally against Render's 512 MB limit. **Answer faithfulness (LLM judge) has
not been measured yet**; the script is ready ([eval/README.md](eval/README.md)).

See also: [docs/DEPLOY.md](docs/DEPLOY.md) · [docs/PRD.md](docs/PRD.md) · [docs/architecture.md](docs/architecture.md) · [docs/design.md](docs/design.md) · [docs/manual-test-plan.md](docs/manual-test-plan.md) · [agent-transcripts/](agent-transcripts/)

## Repository layout

```
apps/api/       FastAPI backend: sessions/messages (Postgres), retrieval (pgvector),
                 agent router + skills, model-provider abstraction (Gemini/Ollama/Anthropic)
apps/web/        React + Vite frontend: streaming chat, citations, Artifact Viewer (sandboxed)
ingestion/       Clone transcript repo -> parse -> chunk -> embed (fastembed) -> upsert into pgvector
eval/            Labelled retrieval eval + results
docs/            Deploy guide, PRD, architecture, design, manual test plan
agent-transcripts/  Phase-by-phase build/verification log (incl. dead ends + fixes)
```

## Prerequisites

- Docker Desktop (with Docker Compose v2+)
- For local-model demo: [Ollama](https://ollama.com) running (`ollama serve`) with
  a model pulled -- **`ollama pull llama3.2:3b` is what this build was actually
  developed and verified against** and is recommended; other small models may
  work but were not tested (see "Troubleshooting" for a real issue found with
  an arbitrary local model)
- For cloud provider: either an Anthropic API key ([console.anthropic.com](https://console.anthropic.com/))
  or a Gemini API key ([aistudio.google.com/apikey](https://aistudio.google.com/apikey)) -- pick whichever
  you have; both are wired up identically via `MODEL_PROVIDER`
- Node.js 20+ and Python 3.11+ only if you want to run components outside Docker

## Install & run (one command)

```bash
cp .env.example .env
```

Edit `.env`:
- Set `MODEL_PROVIDER=ollama` (default, required for the mandatory local demo),
  `anthropic`, or `gemini`.
- If `ollama`: set `OLLAMA_MODEL` to a model you've actually pulled (`ollama list`
  to check). `OLLAMA_BASE_URL` defaults to `http://host.docker.internal:11434` so
  the containerized API can reach Ollama running on your host machine.
- If `anthropic`: set `ANTHROPIC_API_KEY`.
- If `gemini`: set `GEMINI_API_KEY` (get one free at
  [aistudio.google.com/apikey](https://aistudio.google.com/apikey)).

```bash
docker compose up
```

This brings up Postgres (with pgvector), the API (runs Alembic migrations
automatically on startup), and the web frontend.

- Web UI: http://localhost:5173
- API: http://localhost:8000 (docs at http://localhost:8000/docs)
- Postgres: `localhost:5442` (not 5432 — see "Troubleshooting" below)

**The knowledge base is empty until you run ingestion once** (not part of
`docker compose up` by default — it's a one-off job, not a server):

```bash
docker compose --profile ingestion run --rm ingestion
```

This clones `ChatPRD/lennys-podcast-transcripts`, chunks ~303 episodes, embeds them
locally (`BAAI/bge-small-en-v1.5` via fastembed), and upserts into Postgres. A full
run took about 60 minutes on a laptop CPU (downloads the embedding model once, then re-runnable
idempotently — re-running after a `git pull` on the source repo only re-embeds
changed/new episodes' worth of new rows, existing rows are upserted in place).

## Environment variables

See [.env.example](.env.example) for the full list with inline comments. Summary:

| Variable | Required | Purpose |
|---|---|---|
| `POSTGRES_USER`/`PASSWORD`/`DB`/`PORT` | no (safe defaults) | Postgres container config |
| `DATABASE_URL` | yes | SQLAlchemy connection string used by the API + Alembic |
| `MODEL_PROVIDER` | yes | `anthropic`, `gemini`, or `ollama` — the ONLY switch needed to change providers |
| `ANTHROPIC_API_KEY` | only if provider=anthropic | never commit a real value |
| `ANTHROPIC_MODEL` | no | defaults to `claude-sonnet-5` |
| `GEMINI_API_KEY` | only if provider=gemini | never commit a real value |
| `GEMINI_MODEL` | no | defaults to `gemini-2.5-flash` |
| `OLLAMA_BASE_URL` | only if provider=ollama | where `ollama serve` is reachable from the API container |
| `OLLAMA_MODEL` | only if provider=ollama | must match a model you've pulled |
| `EMBEDDING_BACKEND` / `EMBEDDING_MODEL` | no | default `fastembed` / `BAAI/bge-small-en-v1.5`; change here AND re-run ingestion with the same values (`/health` reports `model_mismatch` otherwise) |
| `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_PER_DAY` | no | per-IP chat limits (6 / 40) |
| `ANSWER_CACHE_SIZE` / `ANSWER_CACHE_TTL_SECONDS` | no | cache for repeated stand-alone questions |
| `WEBHOOK_SECRET` | no | enables the n8n webhook |
| `RETRIEVAL_TOP_K` / `RETRIEVAL_MIN_SCORE` | no | retrieval tuning |
| `CORS_ORIGINS` | no | defaults to the local frontend origin |
| `VITE_API_BASE_URL` | yes (frontend) | where the frontend finds the API |

## Local (non-Docker) development

Useful for fast iteration on the API without rebuilding a container each time.

```bash
cd apps/api
python -m venv .venv && source .venv/Scripts/activate   # Windows Git Bash; use bin/activate on macOS/Linux
pip install -r requirements-dev.txt   # + requirements-extras.txt for voice/Chroma/PyTorch
# .env in apps/api/ should point DATABASE_URL at localhost:5442 (see apps/api/.env)
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

```bash
cd apps/web
npm install
npm run dev
```

```bash
cd ingestion
pip install -r requirements.txt
DATABASE_URL=postgresql+psycopg://lenny:lenny@localhost:5442/lenny python ingest.py
```

## Tests

```bash
cd apps/api
source .venv/Scripts/activate
pytest -v
```

Current count: **54 API tests** (run against real Postgres with the full corpus
indexed) and **3 web unit tests** (`cd apps/web && npm test`). CI
(`.github/workflows/ci.yml`) runs lint, the API tests after a 5-episode ingest, the
web tests and the production build.

Requires the `db` container (or a local Postgres) reachable via `DATABASE_URL`.
Retrieval tests skip gracefully (not fail) if ingestion hasn't been run yet.
Provider-toggle tests intentionally point at an unreachable Ollama URL / missing
Anthropic key to exercise real failure-handling code — they don't need a live
Ollama or Anthropic account to pass, so they're portable to any evaluator's
machine.

Retrieval verification script (prints real retrieved chunks for 5 real questions —
run this to *see* retrieval working, not just watch tests pass):

```bash
cd ingestion
DATABASE_URL=postgresql+psycopg://lenny:lenny@localhost:5442/lenny python scripts/verify_retrieval.py
```

Manual UI test plan: [docs/manual-test-plan.md](docs/manual-test-plan.md).

## Troubleshooting

- **Postgres port is 5442, not 5432.** This machine had another project already
  bound to 5432; `.env.example` defaults to 5442 to sidestep that whole class of
  "which Postgres did I actually connect to" bug. Override `POSTGRES_PORT` in your
  own `.env` if you'd rather use 5432 and it's free on your machine.
- **`/health` shows `"database": "unreachable"`**: Postgres container isn't up
  yet, or `DATABASE_URL` doesn't match `POSTGRES_PORT`. `docker compose ps` to
  check container status; `docker compose logs db` for Postgres's own logs.
- **`/health` shows `"ollama": "unreachable"`** (only checked when
  `MODEL_PROVIDER=ollama`): confirm `ollama serve` is actually running on the host
  and `OLLAMA_BASE_URL` is reachable *from inside the API container* — on
  Windows/Mac that's `http://host.docker.internal:11434`, not `localhost`, because
  `localhost` inside a container means the container itself.
- **A chat turn returns an ⚠️ error bubble instead of an answer**: check the
  `error` field / API logs. Most common causes: `OLLAMA_MODEL` isn't pulled
  (`ollama pull <model>`), Ollama timed out (CPU inference of even a small model
  can genuinely take several minutes for a RAG-sized prompt, depending on
  hardware and what else is running — `OLLAMA_TIMEOUT_SECONDS` is tunable, this
  build defaults to 240s), or `ANTHROPIC_API_KEY` is unset/invalid. This is
  graceful failure by design (see architecture.md sec 8d), not a bug — the turn
  is still saved so you don't lose your message.
- **A chat turn returns HTTP 200 with completely empty content, no error**: this
  bit us for real during development -- Ollama silently defaults `num_ctx` to
  2048 regardless of what the model actually supports, so a longer RAG prompt
  can consume the whole window and leave no room to generate. Already fixed in
  this build (`OLLAMA_NUM_CTX` is always sent explicitly), but if you swap in a
  model with a *smaller* context than 4096, lower `OLLAMA_NUM_CTX` to match it.
- **Model choice matters more than you'd expect for RAG.** This build was
  developed and tested against `llama3.2:3b` (`ollama pull llama3.2:3b`) after
  discovering, live, that an arbitrary small fine-tuned model can return
  well-formed HTTP responses containing *incoherent garbage text* despite
  correct retrieval underneath it — no error, just a bad answer. If you swap in
  a different local model and answers look wrong/garbled, suspect the model
  before suspecting the retrieval or prompt code (check `retrieval_hit_count`
  and `citations` on the response first — if those look right, the problem is
  the model, not this codebase).
- **A grounded answer is slow (multiple minutes) on the local provider.** This
  is real, measured CPU-inference latency for a ~3B model doing RAG generation,
  not a hang. `RETRIEVAL_TOP_K` defaults to 3 (not 5) specifically to keep this
  tractable; lowering it further, or switching `MODEL_PROVIDER=anthropic`, are
  the two levers if this matters for your use.
- **`docker compose restart api` doesn't pick up a `.env` change.** `restart`
  reuses the container's already-baked-in environment; use
  `docker compose up -d --force-recreate api` (or `down` + `up`) to actually
  re-read `.env`.
- **Every answer says "the transcripts don't support this"**: ingestion probably
  hasn't been run yet (`SELECT count(*) FROM chunks;` in `psql` should be in the
  thousands after a full run). Run the ingestion profile (see above).
- **Empty citations on an otherwise-good answer**: `RETRIEVAL_MIN_SCORE` may be
  filtering out genuinely-relevant-but-lower-scoring chunks for an unusual phrasing
  of the question — try lowering it in `.env` and restarting the API.
- **`/health` shows `"knowledge_base": "model_mismatch"`**: the index was built with a
  different embedding model than the API is configured for. Re-run ingestion with the
  API's `EMBEDDING_BACKEND`/`EMBEDDING_MODEL`.

## Integrations: n8n, ChromaDB, voice (added after the core build)

- **n8n workflow** (`integrations/n8n/lenny-ask-workflow.json`): Webhook -> Code node signs the request (HMAC-SHA256 over `timestamp.body`) -> HTTP Request to `POST /webhooks/ask` -> JSON response; an empty question gets a 400. Import it into n8n and set `LENNY_API_URL`, `LENNY_WEBHOOK_SECRET` and `NODE_FUNCTION_ALLOW_BUILTIN=crypto`. Set the same `WEBHOOK_SECRET` on the API (empty = endpoint disabled). The endpoint rejects bad signatures, tampered bodies and requests outside a 5-minute replay window. Verified by running real n8n 2.44.6 against the real FastAPI app: a question returned the answer (HTTP 200) and a blank one returned 400. The agent was stubbed for that run, so it proves the workflow and signing, not the LLM answer.
- **ChromaDB backend**: set `VECTOR_BACKEND=chroma`, then run `python -m app.chroma_sync` to copy chunk vectors from Postgres. Chroma stores vectors and ids; full chunk rows (with citation metadata) are loaded from Postgres, so the rest of the code is backend-agnostic. Default stays pgvector. `ChromaStore` is tested against a real in-memory ChromaDB; the Postgres-to-Chroma sync and the `retrieve()` switch were not run end to end here (the embedding model could not be downloaded in the build sandbox).
- **Voice** (`/ws/voice`): stream audio chunks over a WebSocket, send `end`, receive `transcript` then the grounded `answer`. Transcription uses faster-whisper (`WHISPER_MODEL`, default `base.en`). The protocol, size limit and error paths are tested with a fake transcriber; **the real Whisper model has not been run** (weights not downloadable in the build sandbox). There is no browser microphone UI yet.
- Not built: Pinecone, OAuth, WhatsApp Business API.

## Known limitations

- Gemini answer quality is checked only by hand (one live question); there is no GIF yet.
- Answer faithfulness has not been measured (needs an LLM key; see eval/).
- The eval set is small (30 questions) and written from episode titles; read it as a
  sanity check, not a benchmark.
- No multi-session browsing UI and no scheduled corpus refresh.
- Local-model output quality is weaker than the cloud path (shown in the provider badge).
- The corpus has a few duplicate or mislabelled folders upstream (e.g. two folders for
  one Matt LeMay episode); they're indexed as-is.
