# Deploying for free

| Piece | Host (free tier) | Notes |
|---|---|---|
| Postgres + pgvector | [Neon](https://neon.tech) | 0.5 GB storage. The full corpus uses about 0.1 GB (see below). |
| API (FastAPI) | [Render](https://render.com) web service, free plan | 512 MB RAM, sleeps after 15 min idle (first request then takes ~1 min). |
| Frontend (Vite) | [Vercel](https://vercel.com) Hobby | Static build of `apps/web`. |
| LLM | Google Gemini API free tier | Key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey). No card. |
| Embeddings | Local, in the API process | fastembed + ONNX `BAAI/bge-small-en-v1.5`. No API, no cost. |

No credit card is needed for any of these.

## 1. Database (Neon)

1. Create a Neon project (any region near your Render region).
2. In the SQL editor: `CREATE EXTENSION IF NOT EXISTS vector;`
3. Copy the connection string and change the scheme to `postgresql+psycopg://`, keeping `?sslmode=require`.

## 2. Load the transcripts (run once, from your machine)

```bash
cd apps/api
python -m venv .venv && . .venv/Scripts/activate   # or bin/activate
pip install -r requirements-dev.txt tqdm
export DATABASE_URL='postgresql+psycopg://...neon...?sslmode=require'
alembic upgrade head
cd ../../ingestion
python ingest.py            # clones ChatPRD/lennys-podcast-transcripts, then embeds ~19k chunks
```

Ingestion embeds on your CPU (no API calls) and records the embedding model in the
`kb_meta` table. Then check the size:

```sql
SELECT pg_size_pretty(pg_total_relation_size('chunks'));
```

## 3. API (Render)

1. New → Blueprint → pick this repo. `render.yaml` defines `lenny-api` (Docker, free plan).
2. Fill the secret env vars it asks for:
   - `DATABASE_URL`: the Neon string from step 1
   - `GEMINI_API_KEY`: your free key
   - `CORS_ORIGINS`: your Vercel URL (step 4), e.g. `https://lenny-growth-assistant.vercel.app`
   - `WEBHOOK_SECRET`: optional, only if you use the n8n workflow
3. Deploy. The container runs `alembic upgrade head` and then starts uvicorn.
   Check `https://<service>.onrender.com/health`: you want `"status": "ok"` and
   `"knowledge_base": "ok"`. `"model_mismatch"` means the index was built with a
   different `EMBEDDING_MODEL` than the API uses: re-run ingestion.

## 4. Frontend (Vercel)

1. Import the repo, set **Root Directory** to `apps/web` (framework Vite is detected; `vercel.json` sets the SPA rewrite and headers).
2. Env var: `VITE_API_BASE_URL=/api`. `vercel.json` proxies `/api/*` to the Render service (`lenny-api-n6gl.onrender.com`; change it if your service URL differs). Same-origin calls need no CORS and avoid Render's bot check on cross-site requests.
3. Deploy, then put the Vercel URL into the API's `CORS_ORIGINS` (step 3) if you haven't.

## Quotas and protection

- Each chat turn is one Gemini call. The API limits each client IP to
  `RATE_LIMIT_PER_MINUTE` (6) and `RATE_LIMIT_PER_DAY` (40) turns, and answers repeated
  stand-alone questions from an in-memory cache (`ANSWER_CACHE_*`).
- When Gemini returns 429 (free quota used up), the user sees a "free model quota
  reached" message; the retrieved sources are still shown.
- Limits and cache are in-process and reset when the free instance restarts or sleeps.

## n8n webhook

Unchanged: set `WEBHOOK_SECRET` on the API and follow the n8n section in the README.
The webhook is HMAC-signed and is not subject to the per-IP chat limit.
