# Local LLM Benchmark — Фаза 6b (2026-05)

**Дата:** 2026-05-17 → 2026-05-20
**Мета:** обрати локальну LLM для production AiNewsBot замість поточної `llama3.2:latest`. Сценарій — генерація українських новинних постів через ContentWriter+QualityService.
**Залізо:** Ubuntu VM, 4 CPU / 8 GB RAM / swap 10 GB. **Без GPU.**

---

## TL;DR

**Переможець: `gemma3:4b`** — обираємо як основну production-модель.

| | Що | Чому |
|---|---|---|
| 🥇 | **gemma3:4b** | Manual review: **4.70/5** загальна, 4.60/5 семантика, 4.67/5 орфографія. Жодного провалу смислу чи "не перекладу". 7 чистих похвал з 10 новин. |
| 🥈 | gemma3:1b | Backup-варіант для **draft-only** режиму (4× швидша, але якість 3.40/5). |
| ❌ | qwen3:1.7b | Auto-metrics її переоцінювали — manual review показав провали смислу. |
| ❌ | qwen2.5:3b | 50% спотворення смислу (5/10 новин). |
| ❌ | llama3.2:latest | Поточний baseline — найнижча manual оцінка (passed 6/10). |
| ❌ | phi4-mini | Найповільніша (113с/новина), середня якість. |
| ❌ | qwen3:4b, qwen3:8b, deepseek-r1:7b | Reasoning-моделі — функціонально несумісні з нашим pipeline (див. `discarded_models_findings.md`). |

**Speed × Quality trade-off:** gemma3:4b займає ~77с/новина (Pass 2). На 4 CPU без GPU це прийнятно для production з ~10-50 постів/день на тенант.

---

## Методологія

### Golden set

10 реальних опублікованих новин з різних тенантів:
- 3 з тенанту 3 (`Футбол2`, sport): news 1054, 1118, 1330
- 7 з тенанту 6 (`AI Tech`, ai_tech): news 1037, 1269, 1430, 1443, 1447, 1502, 1691

Файл: `tests/llm_benchmark/golden_news.json`.

### Двопрохідний бенчмарк

**Pass 1 — Raw Ollama API:** виклик `/api/generate` напряму через httpx з `format=json`, `keep_alive=0`, `temperature=0.3`, `num_predict=600`. Метрики: tps, prompt_eval_speed, RAM peak, JSON validity.

**Pass 2 — Через production-pipeline:** `ContentWriterAgent.generate_text` + `QualityService.evaluate` (judge зафіксована `llama3.2:latest` — anti-self-grading). Метрики: passed/relevance/quality_score/reject_reason + 7 UA-чеків (cyrillic ratio, ua_letters, foreign_garbage, sentence_sanity, тощо).

**Pass 2.5 — Manual blind review:** top-4 моделі за combined score, оцінювання людиною (1-5 за 5 критеріями: Загальна, Смисл/факти, Орфографія, Тон/стиль, Форматування) + вільні коментарі. Сліпий протокол: моделі позначені A/B/C/D, мапінг прихований до завершення.

### Anti-self-grading

QualityService завжди використовує `llama3.2:latest` як judge, **незалежно** від тестованої моделі. Це уникає ситуації коли модель сама себе оцінює.

---

## Pass 1 — Raw Ollama метрики

| Модель | tps | prompt_eval_tps | total_dur (avg) | RAM peak | JSON valid |
|---|---|---|---|---|---|
| **gemma3:1b** | **28.5** ⚡ | 38.5 | 17с | 2.4 GB | 0/10 |
| **qwen3:1.7b** | 18.8 | 35.2 | 25с | 1.8 GB | 0/10 |
| **qwen2.5:3b** | 14.7 | 34.0 | 30с | 2.0 GB | 0/10 |
| **llama3.2:latest** | 13.7 | 29.7 | 28с | 2.4 GB | 2/10 |
| **gemma3:4b** | 10.7 | 33.5 | 33с | **4.1 GB** | 0/10 |
| **phi4-mini** | 11.6 | 30.0 | 28с | 2.9 GB | 0/10 |

**Спостереження:**

- `gemma3:1b` найшвидша (28.5 tps) — у 2.7× швидше за `gemma3:4b`.
- `gemma3:4b` найважча по RAM (4.1 GB) — близько до межі OOM на 8 GB host.
- **JSON validity провалена** у Pass 1 для всіх — це обмеження `format=json` Ollama, не intrinsic фейл моделей. У Pass 2 (через ContentWriter) текст генерується OK.
- `llama3.2:latest` має 2 валідних JSON — найбільше з усіх (помітно для `format=json` use-case'ів).

---

## Pass 2 — ContentWriter + QualityService

| Модель | Pass rate | Avg relevance | Avg quality | Avg gen_ms | reject_reasons |
|---|---|---|---|---|---|
| **gemma3:1b** | **8/10** (80%) | 0.76 | 0.76 | **20.4с** | low_relevance ×2 |
| gemma3:4b | 7/10 | 0.69 | 0.69 | 76.7с | low_relevance ×3 |
| qwen3:1.7b | 7/9* | 0.77 | 0.77 | 83.6с | low_relevance ×2 |
| qwen2.5:3b | 7/10 | 0.70 | 0.70 | 81.1с | low_relevance ×3 |
| phi4-mini | 7/10 | 0.70 | 0.70 | 112.9с | low_relevance ×3 |
| llama3.2:latest | 6/10 | 0.61 | 0.61 | 88.0с | low_relevance ×4 |

\* `qwen3:1.7b news 1054` — 3 timeout-и поспіль (recurring, специфіка контенту). Виключено з рахунку.

**Спостереження:**

- За auto-metrics різниця між моделями невелика (relevance в межах 0.61-0.77).
- `qwen3:1.7b` мала найвищу relevance — **АЛЕ** manual review це не підтвердив (див. нижче).
- `llama3.2:latest` (baseline) — найнижча pass rate (60%), найнижча relevance (0.61).

---

## ⚠️ Критичне відкриття: AUTO ≠ MANUAL

QualityService на `llama3.2:latest` як judge **систематично переоцінює `qwen3:1.7b` і недооцінює `gemma3:4b`.**

| Модель | Auto rank | Manual rank | Δ |
|---|---|---|---|
| qwen3:1.7b | **#1** (0.809) | **#3** (3.22/5) | ⬇️ -2 |
| gemma3:1b | #2 (0.787) | #2 (3.40/5) | = |
| gemma3:4b | #3 (0.769) | **#1** (4.70/5) | ⬆️ +2 |
| qwen2.5:3b | #4 (0.768) | #4 (3.00/5) | = |

**Чому:** llama3.2 як judge не вміє розпізнати coherent українські тексти від тих що формально схожі. `qwen3:1.7b` пише "по правилах" (триггерить позитивний QS-score), але manually видно що смисл часто спотворений. `gemma3:4b` пише природнішою мовою — QS penalizes за нестандартні формулювання, але manual review високо оцінює.

**Висновок для майбутніх benchmarks:** автоматичну оцінку треба **калібрувати з manual review** не менше ніж один раз на модель. Не можна сліпо вірити QS pass rate.

---

## Manual blind review — деталі

39 з 40 варіантів оцінено (1 пропущено через timeout qwen3:1.7b). Шкала 1-5 за 5 критеріями.

### Загальний ranking

| # | Модель | Загальна | Семантика | Орфографія | Тон/стиль | Форматування |
|---|---|---|---|---|---|---|
| 1 | **gemma3:4b** | **4.70** | 4.60 | 4.67 | 4.90 | 4.90 |
| 2 | gemma3:1b | 3.40 | 3.60 | 4.00 | 4.22 | 4.40 |
| 3 | qwen3:1.7b | 3.22 | 3.22 | 4.11 | 4.22 | 4.11 |
| 4 | qwen2.5:3b | 3.00 | 3.00 | 3.33 | 4.22 | 4.30 |

### Стабільність (нижчий std = передбачуваніша модель)

| Модель | std (Загальна) | min | max | range |
|---|---|---|---|---|
| **gemma3:4b** | 0.67 | **3** | 5 | 2 |
| qwen3:1.7b | 0.97 | 1 | 4 | 3 |
| qwen2.5:3b | 1.15 | 1 | 5 | 4 |
| gemma3:1b | 1.17 | 1 | 5 | 4 |

**Тільки `gemma3:4b` ніколи не написала "поганого" контенту** (мін=3). Інші три мають min=1 — катастрофічні фейли.

### Тематичний аналіз 39 коментарів

| Категорія | qwen2.5:3b | gemma3:1b | qwen3:1.7b | gemma3:4b |
|---|---|---|---|---|
| ❌ **Не переклав** (укр. літерами ru/en) | 2 | 1 | 1 | **0** |
| 🤷 **Не зрозуміло смисл** | **5** | 3 | 3 | **0** |
| ✗ **Неправильні слова** | 2 | 3 | 1 | 1 |
| 📋 **Без тегів/заголовків** | 0 | 1 | 3 | 3 |
| 😅 **Emoji проблеми** | 1 | 0 | 0 | 1 |
| ✨ **Похвала** ("гарно", "зі вкусом") | 2 | 4 | 3 | **7** |

### Spotlight: news=1430 як diagnostic test

Це російськомовна стаття. Три моделі написали "українськими буквами російські слова" замість перекладу:
- ❌ `qwen2.5:3b`: "стаття на російські, не перевело, а написало укр буквами"
- ❌ `gemma3:1b`: "стаття на російські, не переклало"
- ❌ `qwen3:1.7b`: "переведена, посуті новини, оформлена дуже просто"
- ✅ `gemma3:4b`: "Переведена, оформлена, тегів трішки не вистачає"

**Тільки `gemma3:4b` справді переклала.** Сильний дискримінатор для production.

---

## Speed × Quality tradeoff

| Модель | Manual Quality | gen_ms | Quality / second |
|---|---|---|---|
| **gemma3:1b** | 3.40 | 20с | **0.167** ⚡ |
| **gemma3:4b** | **4.70** | 77с | 0.061 |
| qwen3:1.7b | 3.22 | 84с | 0.039 |
| qwen2.5:3b | 3.00 | 81с | 0.037 |

**Інтерпретація:**
- Якщо **critical path** — обираємо `gemma3:4b` (якість значно вища)
- Якщо **batch drafts** з людською вичиткою — `gemma3:1b` ефективніша
- `qwen*` family — обидва аспекти гірші за gemma family

---

## Discarded models — окремий звіт

Файл: `docs/benchmarks/discarded_models_findings.md`

Коротко: `qwen3:4b`, `qwen3:8b`, `deepseek-r1:7b` — **reasoning-моделі**, мають hard-coded `<think>...</think>` блок у chat template. На нашому pipeline (`ContentWriterAgent` з `max_tokens=500`) reasoning з'їдає весь budget, фінальна відповідь порожня або англомовна. Тести:

| Параметри | Time | eval_count | Корисний вивід |
|---|---|---|---|
| `num_predict=500` (production default) | 62с | 500 | `''` (порожньо) |
| `+ "think": false` Ollama option | 61с | 500 | "Okay, I need to write..." (EN leak) |
| `num_predict=2000` + strict system | 255с | 1811 | ✅ але 5× довше, з 1628 reasoning |

**Висновок:** ці моделі **архітектурно несумісні** з AiNewsBot на 4 CPU без GPU. Без custom-trained no-think variant або GPU + збільшеного `max_tokens`.

---

## Покращення промпта (на основі manual коментарів)

Для `gemma3:4b` у production треба:

1. **Завжди додавати теги** в кінці поста — `#Тема1 #Тема2 #Тема3`. У 3 з 10 новин Misha скаржився "не вистачає тегів".
2. **Виділяти заголовок** — жирним з emoji маркером. У кількох випадках не було чіткого title.
3. **Розширити пул emoji** — Misha зазначив "смайлики приїдаються" у news=1330. Робастніший emoji bank у системному промпті.
4. **Post-process на stray tokens** — у news=1691 з'явилось `<unused17>` (Gemma3 special token leak). Або `repeat_penalty: 1.05`, або simple regex post-filter.

---

## Закономірність крашів VM

Під час бенчмарку зафіксовано **7 крашів VMware host** — усі під час Pass 2 (через `/v1/chat/completions`), жодного у Pass 2 (`/api/generate`). Atomic fsync + resume-логіка скрипту врятували дані — жодних втрат.

**Гіпотеза:** VMware host kill при тривалому 100% CPU без розрядки. Це **не дефект моделей**, а специфіка хостингу. Для production-trial працює інший характер навантаження (1 пост / кілька хвилин), VM не повинна крашити.

---

## Production trial — план

**Фаза 1 (Day 1-2):** `gemma3:4b` на тенанті `Спорт форева` (id=3, низько-критичний).
- Зміни: `.env: AI_MODEL=gemma3:4b`, restart `newsbot-worker`, увімкнути `auto_publish_enabled=true` у тенанта.
- Чекаємо 10-20 опублікованих постів.
- Збираємо: `post_feedback` 👍/👎 кнопки (Phase 3.1), manual огляд 5 постів.

**Фаза 2 (Day 2-3):** `gemma3:1b` той самий тенант.
- Той самий процес, для порівняння у живому.

**Метрики trial:**
- 👍/👎 ratio
- Кількість rejected QualityService
- Manual огляд (5-10 постів кожна модель)
- Час від `tasks.created_at` до `tasks.published_at`

**Decision criteria:**
- Якщо `gemma3:4b` дає >70% 👍 → production-default
- Якщо `gemma3:4b` < 50% → fallback на `gemma3:1b` (з обов'язковим human review)
- Якщо обидві < 30% → ескалація: переглянути промпт або piloting Claude API (Фаза 6a).

---

## Артефакти

| Файл | Опис |
|---|---|
| `tests/llm_benchmark/golden_news.json` | 10 фіксованих новин (commit) |
| `scripts/llm_benchmark.py` | Бенчмарк з фіксами: resume, atomic fsync, /no_think, file log |
| `scripts/build_blind_review.py` | Генератор сліпих варіантів top-N |
| `scripts/score_blind_review.py` | Парсер заповнених оцінок + аналіз |
| `scripts/bench_dashboard.py` | Live дашборд прогресу |
| `docs/benchmarks/results_pass1_*.json` (×6) | Raw метрики Pass 1 |
| `docs/benchmarks/results_pass2_*.json` (×7) | Raw метрики Pass 2 |
| `docs/benchmarks/results_pass2_merged.json` | Об'єднані 59 успішних записів |
| `docs/benchmarks/top4_blind.md` | Сліпі тексти top-4 для оцінювання |
| `docs/benchmarks/top4_blind_part{1,2,3}.md` | Розбиті по 3-3-4 новин |
| `docs/benchmarks/top4_blind_key.json` | Мапінг A/B/C/D → модель |
| `docs/benchmarks/blind_review_scored.md` | Зведення manual оцінок |
| `docs/benchmarks/blind_review_scored.json` | Структуровані дані для подальшого аналізу |
| `docs/benchmarks/discarded_models_findings.md` | Чому викинуто qwen3:4b/8b, deepseek-r1 |
| `docs/benchmarks/benchmark_*.log` (×8) | Post-mortem логи прогонів |

---

## Що далі (продовження Roadmap)

1. ✅ **Бенчмарк завершено** — цей документ.
2. 🟡 **Production trial top-2** (2-3 дні) — `gemma3:4b` → `gemma3:1b`.
3. 🟡 **Покращити промпт `gemma3:4b`** перед trial (теги, заголовки, emoji pool).
4. 🟡 **ADR-020** — фінальне рішення з підписом Misha після trial.
5. 🟡 **Cleanup**: видалити невибрані великі моделі (`qwen3:8b`, `deepseek-r1:7b`) — ~11 GB у `ollama_models` volume.
6. 🟡 **Оновити**: `.env`, `.env.example`, `docs/architecture.md:194` (поточний коментар застарілий), `docs/ROADMAP.md`.

---

_Автор: AiNewsBot Team. Питання / discussion — через GitHub Issues._
