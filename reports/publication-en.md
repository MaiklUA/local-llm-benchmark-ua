# Benchmarking 9 local LLMs for a Ukrainian news bot on 4-CPU CPU-only host — and what surprised us

> **TL;DR:** Tested 9 local models on 4 CPU / 8 GB RAM, no GPU. Winner — **gemma3:4b**. Reasoning models (qwen3:4b/8b, deepseek-r1) — architecturally incompatible with our `max_tokens=500` pipeline. Auto-metrics ranked qwen3:1.7b #1 — manual review proved this wrong. Data + scripts open-sourced.

---

## Context

I run **AiNewsBot** — a multi-tenant bot that scrapes Ukrainian RSS news, rewrites them via local LLM, and publishes to Telegram channels. Production used `llama3.2:3b` "because it was the first one I pulled". Wanted to honestly figure out: **is this really the best option for Ukrainian on our hardware?**

**Hardware:** Ubuntu VM, 4 vCPU, 8 GB RAM, swap 10 GB. No GPU. Hosted on VMware.

---

## Models tested

Nine local models, each on 10 fixed Ukrainian news (sport + tech, real production data):

| Model | Size | Family | Reasoning? |
|---|---|---|---|
| llama3.2:latest | 3B | Meta | no |
| qwen2.5:3b | 3B | Alibaba | no |
| qwen3:1.7b | 1.7B | Alibaba | hidden |
| qwen3:4b | 4B | Alibaba | **yes** |
| qwen3:8b | 8B | Alibaba | **yes** |
| gemma3:1b | 1B | Google | no |
| gemma3:4b | 4B | Google | no |
| phi4-mini | 3.8B | Microsoft | no |
| deepseek-r1:7b | 7B | DeepSeek | **yes** |

**Methodology — three passes:**

1. **Pass 1:** raw Ollama API — speed, RAM, prompt-eval metrics.
2. **Pass 2:** through the real production pipeline (ContentWriter + QualityService with a fixed `llama3.2:latest` judge to avoid self-grading).
3. **Pass 3:** blind manual review of top-4 models. I rated each as a Ukrainian native speaker. Separately, Claude (Anthropic's AI) did the same as an independent AI cross-validator. Model labels hidden behind A/B/C/D.

5 criteria × 1-5 scale: Overall, Semantics/factuality, Orthography/grammar, Tone/style, Formatting.

---

## Results — ranking

**100% agreement on ordering** between native human reviewer and AI cross-validator:

| # | Model | Quality (1-5) | Latency P99 | RAM Peak | Recommendation |
|---|---|---|---|---|---|
| 🥇 | **gemma3:4b** | **4.65** | 165s | 6.7 GB / 93% | Production |
| 🥈 | gemma3:1b | 2.95 | 43s | 5.8 GB / 80% | Draft-only |
| 🥉 | qwen3:1.7b | 2.61 | 169s | 6.1 GB / 85% | Not for UA |
| 4 | qwen2.5:3b | 2.35 | 172s | 6.5 GB / 91% | Not for UA |
| baseline | llama3.2:latest | n/a manual | 219s | 4.9 GB / 68% | Worse than gemma family |

**Gap between #1 and #2 — 1.70 points out of 5.** This isn't "a bit better" — it's **categorically different class**.

Pearson correlation between Misha (UA native) and Claude scores: **r = 0.643**, with 72% within ±1 point. Direction agreed. Claude was systematically stricter (avg 2.74 vs Misha 3.59).

---

## Finding #1 — Auto-metrics are MISLEADING

Our QualityService also uses LLM-as-judge (on `llama3.2:latest`). Its auto-ranking:

| Model | Auto rank (QS) | Manual rank | Δ |
|---|---|---|---|
| qwen3:1.7b | **#1** (0.809) | **#3** | ⬇️ -2 |
| gemma3:1b | #2 | #2 | = |
| gemma3:4b | **#3** | **#1** | ⬆️ +2 |
| qwen2.5:3b | #4 | #4 | = |

LLM-as-judge significantly **undervalues gemma3:4b** and **overvalues qwen3:1.7b**. **Why?** llama3.2 as judge recognizes "templatically correct text", but doesn't catch when a model distorts the meaning. qwen3 writes in "correct style" but often produces gibberish. gemma3:4b writes more naturally — judge doesn't recognize the format, knocks it down.

**Lesson:** never trust QS pass rate alone. At minimum one manual review per new model.

---

## Finding #2 — Reasoning models don't fit our pipeline (on CPU)

`qwen3:4b`, `qwen3:8b`, `deepseek-r1:7b` — discarded after spending a day investigating.

`qwen3:4b` chat template has hard-coded `<think>...</think>` block at the start of assistant response. This forces the model to generate reasoning chain before the final text. With our production `max_tokens=500`, reasoning eats the entire budget:

| Config | Time | eval | Useful output |
|---|---|---|---|
| `num_predict=500` (production default) | 62s | 500 | `''` (empty) |
| + `"think": false` Ollama option | 61s | 500 | "Okay, I need to write..." (English reasoning leak) |
| `num_predict=2000` + strict system | **255s** | 1811 (1628 reasoning + 183 output) | ✅ but 5× more expensive |

On 4 CPU without GPU + `max_tokens=500` — these models are **functionally incompatible**. To use them, you need GPU + custom no-think variant. The `/no_think` prefix via chat completions API doesn't work (template injection).

**Lesson:** before deploying a reasoning model in production with limited `max_tokens` — verify it actually produces useful output, not just `<think>` tokens.

---

## Finding #3 — VM crashes during Pass 2

Seven crashes in a single day. Always during Pass 2 (`/v1/chat/completions`), never in Pass 1 (`/api/generate`). Different models, different moments. Hypothesis — **VMware host watchdog** kills VMs that sustain 100% CPU for too long.

How we survived without data loss:
- `atomic fsync` writes (temp file → fsync → atomic rename)
- `--resume` logic in benchmark script (reads existing results, skips done (model, news_id) pairs)

None of the 7 crashes corrupted a single file. Each restart automatically continued from where it left off.

**Lesson:** if your benchmark runs longer than 30 min — mandatory:
- Per-iteration save (not one big dump at the end)
- `os.fsync()` after every write (without it, post-crash files can be "zombie" with binary garbage despite valid inode/size)
- Resume logic that can skip already-done work

---

## Finding #4 — Most instructive failure

Text from qwen2.5:3b about a soccer match "Kolos vs Dynamo":

> *"Coach Ruslan Kovalevskyi, kaskoder Kostyshyn said..."*

In reality, the news mentions **one coach: Ruslan Kostyshyn**. The model split a single name into **two invented people** ("Coach Kovalevskyi" + "kaskoder Kostyshyn"). I gave it 5/5 ("delivery is great, one word ruined it"). Claude gave it 1/5 (factual catastrophe).

**I was fooled.** Good formatting and confident tone deceived me. The AI validator caught a factual fail the native speaker missed. This argues for **dual verification** (human + LLM) when selecting models for a news bot — fast human evaluation has blind spots.

---

## Technical side — capacity planning

Speed on our hardware:

| Model | tokens/sec | P50 latency | Throughput |
|---|---|---|---|
| gemma3:1b | **28.5** ⚡ | 18s | 176 posts/hour |
| qwen3:1.7b | 18.8 | 59s | 43 p/h |
| qwen2.5:3b | 14.8 | 64s | 44 p/h |
| llama3.2 | 13.7 | 54s | 41 p/h |
| phi4-mini | 11.7 | 97s | 32 p/h |
| **gemma3:4b** | 10.8 | 61s | 47 p/h |

For a typical tenant generating 10-50 posts/day — **all models have ≥15× margin**. Speed is not the bottleneck. **Text quality is the bottleneck**.

RAM peak: phi4-mini hit 98% of 8 GB host. gemma3:4b — 93%. This means **multi-tenant parallel generation is impossible** without upgrading to 16 GB.

---

## Why gemma3:4b wins

| Criterion | gemma3:4b | Closest competitor (gemma3:1b) |
|---|---|---|
| Manual quality | **4.65/5** | 2.95/5 |
| Semantics (factual correctness) | 4.65 | 3.45 |
| Orthography (UA correctness) | 4.64 | 3.30 |
| Catastrophic fails | **0** | 4 of 10 texts |
| Foreign-language leaks | **0** | 1 (Russian) + 1 (English) |
| Timeout rate | **0%** | 0% |
| Latency P99 | 165s | 43s (4× faster) |
| Throughput | 47 p/h (22× margin) | 176 p/h (84× margin) |

Crucially, gemma3:4b is the **only model that consistently translated Russian source articles into Ukrainian** — the other three Ukrainian-family models (qwen2.5:3b, gemma3:1b, qwen3:1.7b) left Russian words written in Ukrainian letters in 30-50% of cases.

Weak spot — sometimes doesn't generate hashtags/headers. This is a prompt fix, not a model issue.

---

## What's next

Currently running production trial of `gemma3:4b` on a low-stakes Ukrainian sports tenant. Collecting 10-20 published posts with thumbs-up/down feedback (Phase 3.1 feature). If >70% positive — production default.

---

## Open data + reproducibility

Everything is on GitHub:

- **Golden set** of 10 fixed news (the same input for any future model)
- **Raw results** of all benchmark runs (JSON)
- **Scripts:** benchmark runner, blind review generator, scorer, live dashboard
- **My ratings + Claude ratings + comments** (39 variants × 5 criteria × 2 reviewers = 390 data points)
- **Frozen baseline** for diff-comparing new models

To test a new model on the same baseline:
```bash
docker compose run --rm newsbot-worker python -m scripts.llm_benchmark \
  --pass both --resume --models llama4:7b
```

`--resume` skips already-done (model, news_id) pairs automatically, runs only the new model, merges into baseline. Build a top-N blind review with the new model included, get fresh ratings, compare to this baseline.

---

## Closing thoughts

Three things I wouldn't have known without doing this:

1. **Auto-metrics lie systematically.** Always cross-validate with humans (or independent AI) on a representative sample.
2. **Reasoning models need explicit budget consideration.** Don't blindly drop them into pipelines tuned for non-reasoning models.
3. **Long benchmarks need durability primitives.** Per-iteration save + atomic fsync + resume — these aren't paranoid, they save you when host infrastructure misbehaves.

Best of luck with your benchmarks. If you crank one through this methodology with a different model — would love to see the diff.

---

_Hardware: 4 vCPU / 8 GB RAM / no GPU. Stack: Ollama in Docker, Python, AiNewsBot pipeline. Date: May 2026._
