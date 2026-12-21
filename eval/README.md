# Retrieval eval

`questions.yaml` holds 30 labelled questions (how they were picked and labelled is at
the top of that file). `run_eval.py` embeds each question with the API's own code path,
takes the 10 nearest chunks, and records the rank of the first chunk from a relevant
episode. Every per-question result is in `results/*.json`.

## Results (full corpus: 303 episodes, 17,079 chunks, 2026-12-21)

| Embedding model | recall@1 | recall@3 | recall@5 | recall@10 | MRR@10 |
|---|---|---|---|---|---|
| `all-MiniLM-L6-v2` (sentence-transformers, PyTorch) — previous | 0.433 | 0.633 | 0.700 | 0.767 | 0.551 |
| `BAAI/bge-small-en-v1.5` (fastembed, quantized ONNX) — current | **0.500** | 0.633 | 0.667 | 0.700 | **0.573** |

How to read this:

- With 30 questions, one question moves a recall figure by 0.033. The two models are
  **about equal** on this set: bge-small ranks the right episode first more often,
  MiniLM finds it within the top 10 slightly more often. Neither result is a clear win.
- The reason for the switch is memory, not quality. Peak memory of the API process
  after loading the model and running 3 retrievals (measured on Windows, so Linux
  numbers will differ somewhat): **291 MB with fastembed vs 504 MB with PyTorch**.
  Render's free instance has 512 MB.
- The MiniLM row was first scored with an earlier version of the labels. After fixing
  the labels (same-person rule in `questions.yaml`) it was re-scored with
  `--rescore minilm-baseline` from its stored top-10 lists, which is exact for k ≤ 10.
  The bge row was run with the final labels.
- Recall here means "found the episode the question was written from". Other episodes
  can also answer a question well, so this understates how often retrieval is useful.

### Relevance floor

bge-small gives higher cosine scores than MiniLM, so the old floor (0.15) no longer
filtered anything. On the full index: 4 off-topic questions (cooking, plumbing, sport,
chemistry) had top scores 0.50–0.65; all 30 eval questions had top scores of 0.68 or
more. `RETRIEVAL_MIN_SCORE` defaults to 0.6.

## Faithfulness: not verified

`run_eval.py --faithfulness` generates the app's real answer and asks the configured
LLM to judge each claim against the retrieved excerpts. **It has not been run.** No
Gemini key was available while building, and the local fallback (Ollama `qwen3.5:9b`
on CPU) took more than 10 minutes for a single question, so it was stopped. To run it:

```bash
cd apps/api
MODEL_PROVIDER=gemini GEMINI_API_KEY=... python ../../eval/run_eval.py --name bge-small-faith --faithfulness
```

About 60 Gemini calls (an answer plus a judgement per question), well inside the free
tier's daily limit. `--sleep` spaces the calls out for the per-minute limit.

## Reproduce

```bash
cd apps/api
python ../../eval/run_eval.py --name my-run      # needs DATABASE_URL pointing at an ingested DB
```
