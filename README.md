# Local LLM Benchmark — Ukrainian news generation (2026-05)

> Бенчмарк локальних LLM (через Ollama) для **української генерації новинних постів**.
> 9 моделей × 10 новин × 3 проходи + manual blind review + незалежна AI-cross-validation.
> Залізо: Ubuntu VM, **4 CPU / 8 GB RAM / без GPU**.

---

## TL;DR — переможець

🥇 **`gemma3:4b`** — manual review **4.65/5** (vs baseline `llama3.2:latest` 2.30/5, **2× краще**).

| Модель | Manual blind (1-5) | Pass rate (Pass 2) | tokens/s | RAM peak |
|---|---:|---:|---:|---:|
| **gemma3:4b** 🥇 | **4.65** | 7/10 | 10.7 | 4.1 GB |
| gemma3:1b | 2.95 | 8/10 | **28.5** ⚡ | 2.4 GB |
| qwen3:1.7b | 2.61 | 7/9 | 18.8 | 1.8 GB |
| qwen2.5:3b | 2.35 | 7/10 | 14.7 | 2.0 GB |
| llama3.2:latest | 2.30 | 6/10 | 13.7 | 2.4 GB |
| phi4-mini | ~1.8 | 7/10 | 11.6 | 2.9 GB |
| qwen3:4b, qwen3:8b, deepseek-r1:7b | ❌ | reasoning incompatible | — | — |

**Cross-validation:** manual blind review + незалежний blind review через Claude → 100% згода на топ-1, Pearson 0.643 на per-text оцінках.

📊 Повний звіт: [`reports/local-llm-2026-05.md`](reports/local-llm-2026-05.md)
🔬 Технічний аналіз (capacity, latency, throughput): [`reports/technical-analysis-2026-05.md`](reports/technical-analysis-2026-05.md)
🚫 Чому викинули reasoning-моделі: [`reports/discarded_models_findings.md`](reports/discarded_models_findings.md)

---

## Чому це цікаво

Більшість LLM-бенчмарків роблять на англомовних задачах і high-end залізі (GPU 24GB+). Тут — **інша ніша**:

- **Українська мова** — не англійська, фактично "low-resource" для багатьох LLM
- **Real production task** — news posts для Telegram-каналу (не toy benchmarks)
- **CPU-only, 8 GB RAM** — те що реально доступне solo-розробникам / стартапам без $$$ на GPU-сервер
- **Manual blind review** + **AI cross-validation** замість тільки auto-metrics (які часто переоцінюють новіші моделі)

---

## Методологія (3 passes)

### Pass 1 — Raw Ollama API (швидкість + ресурси)

Виклик `/api/generate` напряму через httpx:
- `seed=42`, `temperature=0.3`, `num_predict=600`, `keep_alive=0` (модель вивантажується між викликами → чистий RAM peak)
- Warmup-call на кожну модель (викидаємо метрики), щоб усунути cold-load шум
- RAM monitoring у окремому потоці (host через `psutil` + Ollama container через `docker stats`)

**Метрики:** `tokens_per_sec`, `prompt_eval_tps`, `total_dur`, `load_dur`, `peak_ram_host_mb`, `ram_ollama_mb`, `response_chars`, `json_valid`, **7 UA rule-based checks**.

### Pass 2 — Production pipeline (опціонально)

End-to-end через ContentWriter + QualityService у реальному production-pipeline (anti-self-grading judge зафіксовано як `llama3.2:latest` щоб модель не оцінювала сама себе). Цю частину **не включено** у цей repo — вона залежить від AiNewsBot internals. Принципи описано у звіті.

### Pass 2.5 — Manual blind review (5 критеріїв)

Top-4 моделі за combined score → **сліпий протокол**: моделі позначені A/B/C/D, мапінг прихований у `top4_blind_key.json` до завершення оцінювання. Reviewer ставить 1-5 за **5 критеріями**:

1. **Загальна** якість поста
2. **Смисл / факти** — чи відповідає оригіналу, без вигадок
3. **Орфографія / граматика**
4. **Тон / стиль**
5. **Форматування** (заголовок, emoji, хештеги)

+ Вільний коментар (для діагностики патернів помилок).

### Cross-validation — Claude blind review

Той самий набір 39 текстів окремо оцінено через Claude (Anthropic API, blind protocol). Результати: 100% згода на топ-1 модель, Pearson 0.643 на per-text оцінках, 72% оцінок у межах ±1 бала.

---

## Що в репо

```
.
├── scripts/
│   ├── llm_benchmark.py        # Pass 1 runner — основний бенчмарк через Ollama API
│   ├── bench_dashboard.py      # live-дашборд прогресу (ANSI, у терміналі)
│   ├── build_blind_review.py   # генерує сліпі варіанти top-N моделей для manual scoring
│   └── score_blind_review.py   # парсить заповнені оцінки → ranking + analysis
├── golden/
│   └── golden_news.json        # 10 фіксованих новин (UA, sport + tech mix)
├── results/                    # raw JSON results (Pass 1, kept for reproducibility)
├── reviews/                    # blind review parts + scoring + Claude cross-validation
└── reports/                    # консолідовані звіти (main + technical + discarded)
```

---

## Як запустити

### 1. Поставити Ollama + pull моделі

```bash
# Ubuntu / macOS:
curl -fsSL https://ollama.com/install.sh | sh
ollama serve &

for m in llama3.2 gemma3:1b gemma3:4b qwen3:1.7b qwen2.5:3b phi4-mini; do
  ollama pull "$m"
done
```

### 2. Поставити Python deps

```bash
pip install -r requirements.txt
```

### 3. Прогнати бенчмарк

```bash
python scripts/llm_benchmark.py \
    --ollama http://localhost:11434 \
    --models gemma3:4b,qwen3:1.7b,llama3.2 \
    --golden golden/golden_news.json \
    --out results/
```

Опції:
- `--limit N` — перші N новин з golden set (для швидкого smoke-тесту)
- `--news-ids 1,2,5` — тільки конкретні новини
- `--resume` — продовжити з місця де перервалося (atomic fsync writes — переживають VM crash)
- `--no-warmup` — пропустити warmup (швидше, але перший replicate шумний)
- `--ollama-container <name>` — назва docker-контейнера для RAM peak з `docker stats`

### 4. Live прогрес (опціонально)

В іншому терміналі:
```bash
python scripts/bench_dashboard.py
```

### 5. Згенерувати manual blind review

```bash
python scripts/build_blind_review.py \
    --results results/results_<timestamp>.json \
    --top 4
```

→ створить `reviews/top3_blind.md` зі сліпими варіантами + `top3_blind_key.json` з мапінгом.

Прочитай файл, постав `[1-5]` біля кожного варіанта, тоді:

```bash
python scripts/score_blind_review.py
```

→ створить ranking з розкритим мапінгом A/B/C/D → модель.

---

## Що варто знати про результати

### Reasoning-моделі архітектурно несумісні

`qwen3:4b`, `qwen3:8b`, `deepseek-r1:7b` — викинуті бо їх **chat template вшиває `<think>...</think>` блок**. При `max_tokens=600` модель витрачає 90% бюджету на reasoning, фінальна відповідь обрізається. Workaround `/no_think` префікс для qwen3 працює нестабільно (зашитий у template). Детально: [`reports/discarded_models_findings.md`](reports/discarded_models_findings.md).

### Auto-metrics переоцінюють деякі моделі

LLM-as-judge (QualityService через `llama3.2`) систематично давав вищі оцінки `qwen3:1.7b` ніж manual reviewer. У production кейсах це означає: **не довіряти auto-score без manual sample check**.

### gemma3:1b найшвидша, але якість 1.58× гірша

Якщо потрібно draft-only (швидко чорнове) на слабкому залізі — `gemma3:1b` 28.5 tps vs 10.7 у `gemma3:4b`. Для production user-facing постів — `gemma3:4b`.

### RAM peak 4.1 GB на gemma3:4b — близько до межі

На 8 GB RAM host треба `OLLAMA_NUM_PARALLEL=1` + swap 6+ GB як safety net. Інакше OOM-ризик якщо паралельно інші процеси (browser scrape, embeddings).

---

## Reproducibility

Усі параметри зафіксовані: `seed=42`, `temperature=0.3`, `num_predict=600`. Golden_news.json — той самий 10-record dataset (sport + tech, UA + EN sources). Raw JSON results у `results/` — можна перерахувати rankings у іншим способом якщо не подобається наш combined score.

**Якщо ваш running config дає сильно інші результати** — це або:
- інша версія моделі (Ollama теги іноді оновлюються, перевір `ollama show <model>` digest)
- інша temperature / num_predict
- інше залізо (GPU vs CPU значно змінює `tokens_per_sec`)

---

## Розширення на свої use-cases

Якщо хочеш повторити для **своєї** task (не Ukrainian news):

1. Заміни `golden/golden_news.json` на свої приклади (формат: `[{"id", "article_title", "content_text", "tenant_topic", "niche"}, ...]`)
2. Зміни `build_prompt()` у `scripts/llm_benchmark.py` під свій use-case
3. Якщо твоя мова не українська — заміни `ua_checks()` під свою мову (cyrillic_ratio, ua_letters не релевантні для not-UA)

---

## Контрибуції

PR приємно бачити, особливо:
- 🆕 нові моделі що варто додати у shortlist
- 🐛 баги у методології (особливо anti-self-grading edge cases)
- 🌍 адаптація `ua_checks` під інші мови
- 📊 порівняння на іншому залізі (M-series Apple Silicon, ARM, AMD)

---

## Автор + контекст

Made by **Misha (Maikl)** ([@MaiklUA](https://github.com/MaiklUA)) — частина dev-роботи над AI-бот для генерації українських новин у Telegram-каналах. Сам продукт — приватний; цей бенчмарк публічний бо методологія варта поширення.

Якщо знадобиться `Pass 2` integration (через свій ContentWriter+QualityService pipeline) — пиши, поділюся принципами без розкриття code.

---

## Ліцензія

[MIT](LICENSE) — використовуй як хочеш у комерційних і non-commercial проєктах. Атрибуція приємна, але не обов'язкова.
