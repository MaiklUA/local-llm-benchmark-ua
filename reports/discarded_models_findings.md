# Discarded Models — Findings Log

Свідчення для звіту ADR-020 чому `qwen3:4b`, `qwen3:8b`, `deepseek-r1:7b` викинуто
зі shortlist у бенчмарку Фази 6b. Дата збору даних: **2026-05-19**.

## Контекст залiза
- Ubuntu VM, **4 CPU / 8 GB RAM**, swap 10 GB. Без GPU.
- Ollama в Docker. `OLLAMA_NUM_PARALLEL=1`.
- Бенчмарк викликає моделі через ContentWriterAgent → AIService → `/v1/chat/completions`
  (OpenAI-compat) з `max_tokens=500`, `temperature=0.3`.

## Root cause — reasoning mode хардкодений у chat template qwen3

З `ollama show qwen3:4b --modelfile` (кінець TEMPLATE):

```
{{- if and (ne .Role "assistant") $last }}<|im_start|>assistant
<think>
{{ end }}
```

Template **автоматично відкриває `<think>` блок** на початку кожної assistant-відповіді
незалежно від prompt'у користувача. Тобто:

- `/no_think` префікс у user message **ігнорується** через chat completions
- модель змушена згенерувати reasoning до фінальної відповіді
- це з'їдає token budget і викликає таймаути

deepseek-r1:7b аналогічно — це explicit reasoning model (R1 = Reasoning), генерує
explicit chain-of-thought до відповіді.

## qwen3:4b — 3 діагностичних тести на простому промпті

Промпт (UA): "Напиши коротко українською 3 речення про матч Манчестер Юнайтед vs
Ліверпуль. Зосередься на голі Бенджаміна Сеско."

| # | Параметри | Time | eval_count | Корисний вивід | Висновок |
|---|---|---|---|---|---|
| 1 | `num_predict=500` (production default) | 62с | 500 | `''` (порожній) | Reasoning з'їв весь budget. Це режим Pass 2. |
| 2 | `+ "think": false` (Ollama option) | 61с | 500 | `'Okay, I need to write three short Ukrainian sentences about...'` (англійська) | `think:false` НЕ вимикає reasoning — він просто витікає в основну відповідь plain text |
| 3 | `num_predict=2000` + strict system prompt "Відповідай ОДРАЗУ фінальним текстом" | **255с (~4 хв)** | 1811 (≈1628 reasoning + 183 вивід) | `'У матчі Манчестер Юнайтед проти Ліверпуля Бенджамін Сеско відзначив важливий гол. Гол Сеско відбувся у 75-й хвилині та вплинув на результат матчу. Це було першим голом Сеско в сезоні.'` | Працює, але потребує **5× більше токенів** і **4× довше**. |

## Інші зібрані дані

### Pass 1 (raw `/api/generate`, без reasoning context)
- `qwen3:4b`: tps ≈ 10.7 (з обірваного запуску 17:25, та повторно 18:08-09)
- Pass 1 не йде через chat completions → reasoning не активується автоматично

### Pass 2 smoke test (з нашим `/no_think` патчем, через chat completions)
- `qwen3:1.7b`: 2/2 успішно, 60-64с/новина (модель встигає швидко пройти thinking)
- `qwen3:4b`: 2/2 **timeout 600с** (модель не встигає — повільніша + reasoning)

### Спостереження по аналогам
- `qwen3:8b` — НЕ тестовано, але: важча версія `qwen3:4b` з тим самим chat template +
  ~2× повільніша інференс на 4 CPU. Прогноз: гірше за 4b, точно не вкладеться у 600с timeout.
- `deepseek-r1:7b` — НЕ тестовано детально, але explicit reasoning model.
  За дизайном генерує CoT блок ще більший за qwen3.

## Чому це **не "недопрогон"**, а production-висновок

Виробничий pipeline AiNewsBot використовує:
- `ContentWriterAgent.generate_text(max_tokens=500)` — це фундаментальна частина прод-коду
- Single-threaded Ollama (`OLLAMA_NUM_PARALLEL=1`) — не паралелізуємо генерацію
- 4 CPU без GPU — поточне залізо

Для функціональності в цьому середовищі модель **мусить** генерувати корисний вивід
у межах ~500 токенів за прийнятний час (10-90с). Reasoning-моделі цього робити **не можуть**:

| Модель | Прогноз Pass 2 з prod max_tokens=500 |
|---|---|
| `qwen3:4b` | Порожній вивід (1) або англомовний leak (2). 60+с/запит. |
| `qwen3:8b` | Те ж саме, повільніше (≥120с/запит). |
| `deepseek-r1:7b` | Чистий R1-стиль reasoning, ще довше. |

**Висновок:** ці 3 моделі потребують або (a) custom-trained no-think варіант,
або (b) збільшення `max_tokens` у production до 2500+ що неприпустимо для нашого
телеграм-формату коротких новин, або (c) GPU.

## Рекомендація для ADR-020

Чесно зафіксувати у звіті:
1. Reasoning-сімейство (qwen3:4b/8b, deepseek-r1) **функціонально не підходить** для
   AiNewsBot на поточному залізі і з поточним production-кодом.
2. Refresh shortlist для майбутніх бенчмарків — викинути reasoning-категорію
   допоки не з'явиться GPU або не зміниться pipeline.
3. Не позначати ці моделі як "повільні" — точніше, **архітектурно несумісні**:
   reasoning архітектура vs token budget pipeline.
