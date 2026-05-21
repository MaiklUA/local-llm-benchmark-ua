# Технічний аналіз LLM-бенчмарку — capacity, latency, навантаження

**Дата:** 2026-05-20
**Звіт фокусується на технічних характеристиках:** швидкість, RAM, throughput, failure modes. **Без оцінки якості тексту** (це — окремий документ `local-llm-2026-05.md`).
**Залізо:** Ubuntu VM, 4 vCPU / 8 GB RAM / 10 GB swap. Без GPU. Hosted on VMware.

---

## TL;DR — capacity planning

| Розмірність | Що нам сказали дані |
|---|---|
| **Throughput per worker** | 32-176 постів/годину залежно від моделі. Усі моделі мають **≥15× margin** для типового тенанта (50 постів/день). |
| **Latency P50** | 18-97 секунд на новину (через ContentWriter+QualityService) |
| **Latency P99** | 43-287 секунд — **планувати timeout 600с** в AIService для всіх моделей |
| **RAM ceiling** | Більшість моделей споживають **65-98% хост-RAM**. `phi4-mini` на межі OOM (7069 MB / 7200 MB). |
| **VM stability** | **7 крашів VMware host** за день — НЕ пов'язано з конкретною моделлю. Pattern: тривалий 100% CPU під час Pass 2. Atomic fsync + resume врятували дані. |
| **Failure rate** | qwen3:1.7b — 2 timeout-и, qwen2.5:3b/phi4-mini — по 1. **gemma family — 0 timeout-ів**. |
| **Промпт швидкість** | Bottleneck при довгих новинах. gemma3:1b найшвидша (4.7с/промпт), phi4-mini найповільніша (16с). |

---

## 1. PASS 1 — Швидкість в "стерильних" умовах

Виклик `/api/generate` напряму, без QS overhead, з `keep_alive=0`, `temperature=0.3`.

| Модель | tps (gen) | prompt_eval_tps | total_dur (sec) | eval_dur (sec) | load_dur (sec) | RAM_MB |
|---|---|---|---|---|---|---|
| **gemma3:1b** | **28.5±1.0** ⚡ | **110.4±6.7** | 14.5±5.6 | 8.3±3.7 | 1.2±0.1 | 2598 |
| qwen3:1.7b | 18.8±2.1 | 69.8±6.0 | 35.3±12.1 | 25.9±7.2 | 0.8±0.1 | 1791 |
| qwen2.5:3b | 14.8±0.7 | 37.0±2.0 | 34.5±16.6 | 16.4±6.3 | 1.7±0.3 | 1979 |
| llama3.2:latest | 13.7±1.0 | 39.0±2.3 | 26.3±10.4 | 10.0±2.8 | 2.6±0.0 | 2366 |
| phi4-mini | 11.7±0.7 | 32.4±1.8 | 28.0±13.4 | 8.6±2.7 | 2.7±0.1 | 2881 |
| **gemma3:4b** | 10.8±0.7 | 33.5±1.4 | 31.9±14.0 | 12.0±2.1 | 4.1±2.0 | **4075** |

**Висновки:**

1. **`gemma3:1b` — найшвидша на всіх метриках** (tps, prompt_eval, total_dur).
2. **`gemma3:4b` — найповільніша по gen tps** (10.8) — нормально для 4B-моделі на CPU.
3. **`load_dur` низький** (0.8-4.1с) — Ollama швидко завантажує моделі з диску.
4. **`prompt_eval_tps` дискримінує**: gemma3:1b 110 vs phi4-mini 32 — **різниця 3.4×**. Це впливає на час реальних промптів з довгим контекстом.

### Аналіз prompt eval — bottleneck при довгих новинах

Production prompt ContentWriter ≈ 500-600 токенів (style template + новина 1-3 KB):

| Модель | prompt_tokens (avg) | prompt_tps | **secs тільки на читання промпта** |
|---|---|---|---|
| gemma3:1b | 517 | 110.4 | **4.7с** |
| qwen3:1.7b | 562 | 69.8 | 8.1с |
| qwen2.5:3b | 581 | 37.0 | 15.7с |
| llama3.2:latest | 508 | 39.0 | 13.0с |
| phi4-mini | 519 | 32.4 | **16.0с** ⬇️ |
| gemma3:4b | 517 | 33.5 | 15.4с |

**3-кратний розкид** на читанні промпта. Для новин з довшим content_text (1-2 KB) це додаткові 5-15 секунд latency.

---

## 2. PASS 2 — Production-pipeline latency

Через ContentWriter + QualityService — це реальне production-навантаження.

### Latency distribution

| Модель | min | avg | P50 | P75 | P90 | max (P99) | std | n |
|---|---|---|---|---|---|---|---|---|
| **gemma3:1b** | 8.0с | **20.4с** | 17.9с | 37.3с | 43.2с | 43.2с | 14.2 | 20 |
| gemma3:4b | 27.0с | 76.7с | 60.9с | 126.0с | 157.5с | 164.8с | 53.5 | 25 |
| qwen2.5:3b | 23.2с | 81.1с | 64.3с | 150.1с | 172.0с | 172.0с | 57.9 | 20 |
| qwen3:1.7b | 30.7с | 83.6с | 59.2с | 132.0с | **168.6с** | 168.6с | 53.4 | 18 |
| llama3.2:latest | 24.2с | 88.0с | 54.3с | 174.4с | **219.1с** | 219.1с | 78.0 | 20 |
| phi4-mini | 29.1с | 112.9с | 96.9с | 169.4с | **286.6с** | 286.6с | 91.3 | 20 |

**Висновки:**

1. **`gemma3:1b` на голову швидша** (P99 43с vs 165-287с у інших). Це **4-7× швидше** за конкурентів у production-pipeline.
2. **Хвости тяжкі**: std ≈ 0.7-1.0× від avg. Latency розподіл — НЕ нормальний, є важкий long-tail.
3. **`phi4-mini` найповільніша**: P99 = 287с, майже половина від нашого timeout=600с.
4. **`gemma3:4b` consistent**: P90 = 158с, std = 53 — більш передбачувана за phi4-mini/llama3.2.

### Throughput (single worker, 24/7)

| Модель | avg_gen_s | posts/hour | posts/day | Для типового тенанта (10-50/день) |
|---|---|---|---|---|
| **gemma3:1b** | 20.4с | **176** | 4230 | ✅ 84× margin |
| **gemma3:4b** | 76.7с | 47 | 1127 | ✅ 22× margin |
| qwen2.5:3b | 81.1с | 44 | 1066 | ✅ 21× margin |
| qwen3:1.7b | 83.6с | 43 | 1033 | ✅ 20× margin |
| llama3.2:latest | 88.0с | 41 | 982 | ✅ 19× margin |
| phi4-mini | 112.9с | 32 | 765 | ✅ 15× margin |

**Висновок:** для тенанта на 10-50 постів/день — **усі моделі мають великий margin**. Швидкість критична лише при:
- Batch-генерації 100+ драфтів одночасно (gemma3:1b)
- Multi-tenant без вертикального масштабування (gemma3:1b)
- Real-time response на user-trigger (gemma3:1b)

Для **scheduled posting** (Phase 4 — таймери) **gemma3:4b підходить ідеально** — кожен пост займає ≤2.5 хв.

---

## 3. PER-NEWS COMPLEXITY — які новини "дорожчі"

Підраховано середній gen_ms на кожну news_id серед всіх моделей.

| news_id | avg_ms | min_ms | max_ms | std | n | Тема |
|---|---|---|---|---|---|---|
| **1269** | **169742** | 43193 | 286553 | 72271 | 13 | Anthropic vs OpenAI (довга аналітика) |
| **1502** | **168498** | 41792 | 253565 | 68688 | 12 | Cerebras IPO (комплексна історія) |
| **1037** | **132110** | 37296 | 174398 | 45742 | 13 | Perceptron Mk1 (технічна) |
| 1447 | 75051 | 19044 | 110665 | 29313 | 12 | Claude /goals (тех. деталі) |
| 1443 | 59276 | 17888 | 96903 | 24095 | 12 | Lapathoniia (UA-новина) |
| 1118 | 37334 | 8789 | 67279 | 20328 | 13 | Sport-цитата |
| 1691 | 33408 | 10836 | 60872 | 16071 | 12 | Drones-bees |
| 1330 | 32540 | 8121 | 58366 | 14925 | 13 | FIFA halftime |
| **1054** | **27195** | 9256 | 38492 | 9774 | 11 | Sport-коротка |
| **1430** | **25192** | 8047 | 33112 | 8600 | 12 | Vodafone 5G |

**Шкала складності — 6.7× розкид:**
- **Прості (25-40с)**: short content_text, прості факти (спорт, телекомунікації)
- **Середні (60-130с)**: тех-новини, ~1 KB контенту
- **Складні (130-170с)**: довгі аналітичні статті VentureBeat з графіками/цитатами

**Висновок:** **затримка масштабується з довжиною content_text**, не з тематикою. Для capacity planning — взяти **P99 на найскладнішій news** як upper-bound: ~290с (phi4-mini) або ~165с (gemma3:4b).

---

## 4. RAM ANALYSIS — критичний для нашого host (8 GB)

| Модель | ram_ollama_avg | ram_ollama_max | peak_host_avg | peak_host_max | % від host (8GB) |
|---|---|---|---|---|---|
| llama3.2:latest | 2366 MB | 2366 MB | 4850 MB | 4931 MB | 68% |
| qwen3:1.7b | 1791 MB | 1791 MB | 5905 MB | 6145 MB | 85% |
| qwen2.5:3b | 1979 MB | 1979 MB | 5652 MB | 6520 MB | 91% |
| **gemma3:1b** | 2598 MB | 3525 MB | 5714 MB | 5760 MB | 80% |
| **gemma3:4b** | 4075 MB | 4075 MB | 5934 MB | **6671 MB** | **93%** |
| **phi4-mini** | 2881 MB | 2881 MB | 6596 MB | **7069 MB** | **98%** ⚠️ |

**Висновки:**

1. **`phi4-mini` критично близько до OOM** — пік 7069 MB з 7200 MB available. На VM лишається ~130 MB margin → swap thrashing.
2. **`gemma3:4b` теж margin тільки 530 MB** — не для multi-tenant навантаження.
3. **`llama3.2:latest` найбезпечніша по RAM** — пік 4931 MB (68%). Запас 2270 MB.
4. **Peak_host_avg > ram_ollama** через всі контейнери: postgres, redis, worker, ollama runtime, OS cache.

**Висновок для production:**
- Якщо обираємо `gemma3:4b` — **зупиняти необов'язкові сервіси** (n8n, minio, telegram-bot, web) під час Pass 2.
- Або **перехід на 16 GB RAM** — це усуне 100% ризик OOM.
- **Swap 10 GB** — налаштовано, але користуватись активно небажано (повільно).

---

## 5. VM CRASHES — паттерн 7 крашів за день

| # | Час | Останній log | Pass | Модель | news |
|---|---|---|---|---|---|
| 1 | 17:25 | (старий лог) | Pass 2 | qwen3:1.7b | (rebooted before atomic fsync — дані втрачено) |
| 2 | 20:22 | benchmark_185059.log | Pass 2 | gemma3:4b | news=1447 |
| 3 | 20:47 | benchmark_203246.log | Pass 2 | gemma3:4b | news=1269 |
| 4 | 21:14 | benchmark_210232.log | Pass 2 | phi4-mini | news=1037 |
| 5 | 21:37 | benchmark_212410.log | Pass 2 | phi4-mini | news=1430 |
| 6 | 22:20 | benchmark_215010.log | Pass 2 | phi4-mini | news=1691 |
| 7 | 23:02 | benchmark_223302.log | Pass 2 | qwen2.5:3b | news=1447 |

**Pattern (зі статистики):**

- **100% крашів — у Pass 2** (через `/v1/chat/completions`).
- **0% крашів — у Pass 1** (через `/api/generate`).
- **Різні моделі**: gemma3:4b ×2, phi4-mini ×3, qwen2.5:3b ×1, qwen3:1.7b ×1. **Не специфіка моделі.**
- **Не корреляція з RAM**: phi4-mini (max 7069 MB) і qwen2.5:3b (max 6520 MB) обидва крашили. Але gemma3:4b (max 6671 MB) — теж. **Не корреляція з peak RAM.**
- **Корреляція з тривалим CPU**: усі Pass 2 запити = 60-290с при 300%+ CPU.

**Гіпотеза (не підтверджена):** **VMware host kill при тривалому 100% CPU**. Можливо watchdog у host чи resource isolation спрацьовує. Це **infrastructure issue**, не моделі.

**Якщо випадково VMware: пом'якшити можна так:**
- зупиняти необов'язкові контейнери (n8n, minio, telegram, web) під час масивної генерації
- nice +10 для Ollama-процесу
- запити менше — частіше (rate limit на тенанта)
- перенесення в інший hypervisor / bare metal / GPU

---

## 6. FAILURE MODES — типи помилок

| Модель | gen_timeout (600с) | qs_fail | Total fail | Fail rate |
|---|---|---|---|---|
| **gemma3:4b** | 0 | 0 | 0 | **0%** ✅ |
| **gemma3:1b** | 0 | 0 | 0 | **0%** ✅ |
| llama3.2:latest | 0 | 0 | 0 | **0%** ✅ |
| qwen2.5:3b | 1 | 0 | 1 | 10% |
| phi4-mini | 1 | 0 | 1 | 10% |
| qwen3:1.7b | 2 | 0 | 2 | 20% |

**Висновки:**

1. **gemma family — 0 timeout-ів за весь бенчмарк**. Найнадійніша.
2. **qwen3:1.7b news 1054** — recurring timeout (тричі поспіль). Це специфіка news content, не випадковість.
3. **`reject_reason`-ів типу qs_fail немає** — QualityService завжди повертає вердикт, не падає.
4. **Reasoning-моделі (qwen3:4b/8b, deepseek-r1) — discarded** з 100% timeout у Pass 2 з production-pipeline (`max_tokens=500`).

---

## 7. DISCARDED MODELS — детальна технічна несумісність

З `discarded_models_findings.md`. Test data на простому промпті:

### qwen3:4b — chat template hard-codes `<think>...</think>` префікс

| Конфіг | Time | eval_count | Корисний вивід |
|---|---|---|---|
| `num_predict=500` (production default) | 62с | 500 | `''` (порожньо) |
| `+ "think": false` Ollama option | 61с | 500 | EN reasoning leak ("Okay, I need to...") |
| `num_predict=2000` + strict system | **255с** | 1811 (1628 reasoning + 183 output) | ✅ але 5× дорожче |

**Висновок:** на 4 CPU без GPU + `max_tokens=500` — **функціонально неюзабельна**. Потребує GPU або custom-trained no-think variant.

### qwen3:8b, deepseek-r1:7b

Аналогічно — reasoning-сімейство. Не тестовано Pass 2 (передбачено гірше за qwen3:4b).

**Технічна нота:** ці 3 моделі займають у `ollama_models` volume ~11 GB. Cleanup `ollama rm` звільнить простір.

---

## 8. ВИСНОВКИ ДЛЯ PRODUCTION (capacity recommendations)

### Якщо обираємо gemma3:4b (рекомендовано)

| Параметр | Значення | Коментар |
|---|---|---|
| Single news latency | 60-165с (P50-P99) | Прийнятно для scheduled posts |
| Throughput | 47 постів/год | 22× margin для 50 п/день/тенант |
| RAM ceiling | 4 GB модель + ~2 GB overhead = **6.7 GB peak** (93%) | На межі. Зупиняти необов'язкові контейнери |
| Timeout setting | 600с (вже встановлено) | Безпечний margin для P99 (165с) × 3.6 |
| Concurrent | **1** (`OLLAMA_NUM_PARALLEL=1`) | Multi-tenant — серіалізувати |
| VM stability | Можливі краши при тривалому 100% CPU | Atomic fsync + resume врятовують дані |

### Якщо `gemma3:4b` крашить занадто часто

**Fallback на gemma3:1b** (draft-only mode):
- Latency: 8-43с (P50-P99)
- Throughput: 176 постів/год
- RAM: 2.6 GB модель = 5.7 GB peak (80%) — безпечніше
- **Якість гірша** (manual 3.40/5 vs 4.70/5) — потрібна людська вичитка

### Можливості до scale-up

| Сценарій | Що міняти | Очікуваний gain |
|---|---|---|
| **10× throughput** | `OLLAMA_NUM_PARALLEL=4` + 16 GB RAM | 47 → 200+ постів/год |
| **5× quality** | GPU (NVIDIA T4 / RTX 3060+) | gemma3:4b 60с → ~10с + reasoning-моделі стають reasonable |
| **Multi-tenant без serialization** | Окремий Ollama-instance per tenant | scale horizontal, без поділу RAM |
| **На 4 vCPU без GPU** | gemma3:4b + зупинені непотрібні сервіси | Поточна конфігурація — оптимум |

---

## 9. РЕАЛІСТИЧНИЙ "load profile" для AiNewsBot

Базуючись на цьому бенчмарку:

| Конфіг | Постів/день/тенант | Латенсі P99 | RAM headroom | Fail rate | Рекомендовано |
|---|---|---|---|---|---|
| **gemma3:4b + 4 vCPU + 8 GB** | 10-50 | 165с | 0.5 GB ⚠️ | ~0% | ✅ Production |
| **gemma3:1b + 4 vCPU + 8 GB** | 50-500 | 43с | 1.5 GB | ~0% | ⚠️ Тільки drafts |
| **gemma3:4b + 4 vCPU + 16 GB** | 10-100 | 165с | 8 GB | ~0% | ✅ Якщо є бюджет |
| **gemma3:4b + GPU + 16 GB** | 100-1000+ | ~10с | 8 GB | ~0% | ✅ Long-term scale |

---

## 10. Що моніторити в production

Метрики які важливо логувати після переходу на gemma3:4b:

1. **`gen_ms_p99`** на тенант — щотижня. Якщо росте → довші новини або degradation.
2. **`peak_ram_host_mb`** — alarm при > 6800 MB (95% порог).
3. **`error_gen` count** — якщо > 5% запитів → timeout треба підняти або модель змінити.
4. **VM uptime** — якщо крашить > 1 раз на тиждень → переходити на іншу інфраструктуру.
5. **`tasks.duration` distribution** — long-tail розраховувати щотижня.

---

_Документ автогенерований на основі результатів `docs/benchmarks/results_pass{1,2}_*.json` та логів. Версія: 2026-05-20._
