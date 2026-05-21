"""Генерує `top3_blind.md` зі сліпими варіантами top-N моделей для manual scoring.

Логіка:
1. Завантажує results_*.json з `scripts/llm_benchmark.py` (Pass 1)
2. Ranking моделей по `ua_checks.ua_score` (rule-based UA quality, 0..1)
3. Бере top-N моделей (--top, default 3)
4. Перемішує (seed=42) їх label'и на A/B/C... для сліпого тесту
5. Для кожної новини виводить варіанти від цих моделей як ### блоки
6. Пише top3_blind.md + top3_blind_key.json (мапінг A→model для розкриття після)

Запуск:
    python scripts/build_blind_review.py --results results/results_<ts>.json
"""
from __future__ import annotations

import argparse
import json
import random
import string
from collections import defaultdict
from pathlib import Path
from statistics import mean


def combined_score(records: list[dict]) -> float:
    """Ranking — середнє ua_score (з ua_checks). Кращі моделі = вищий UA score."""
    n = len(records)
    if not n:
        return 0.0
    uas = [r.get("ua_checks", {}).get("ua_score", 0) for r in records if "ua_checks" in r]
    return round(mean(uas), 3) if uas else 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True, help="path to results_*.json (with 'response' field per record)")
    ap.add_argument("--top", type=int, default=3, help="how many top models to include")
    ap.add_argument("--out", default="reviews/top3_blind.md")
    ap.add_argument("--key-out", default="reviews/top3_blind_key.json")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    data = json.loads(Path(args.results).read_text(encoding="utf-8"))

    # Згрупувати по моделі (пропускаємо записи з помилками)
    by_model: dict[str, list[dict]] = defaultdict(list)
    for r in data:
        if r.get("error"):
            continue
        by_model[r["model"]].append(r)

    if not by_model:
        raise SystemExit("No successful records in results file")

    # Ranking
    scored = sorted(
        ((m, combined_score(recs), recs) for m, recs in by_model.items()),
        key=lambda x: x[1],
        reverse=True,
    )
    print("=== Ranking (avg ua_score per model) ===")
    for m, sc, _ in scored:
        print(f"  {sc:.3f}  {m}")
    top_models = scored[: args.top]
    print(f"\nTop-{args.top}: {[m[0] for m in top_models]}")

    # Сліпий мапінг label → model (random)
    rng = random.Random(args.seed)
    labels = list(string.ascii_uppercase[: len(top_models)])
    rng.shuffle(labels)
    label_to_model = {labels[i]: top_models[i][0] for i in range(len(top_models))}
    model_to_label = {v: k for k, v in label_to_model.items()}

    # Зібрати всі унікальні news_id
    news_ids = sorted({r["news_id"] for r in data})

    # Збудувати markdown
    lines = [
        "# Manual blind review — top-{} моделі\n".format(args.top),
        "> **Шкала:** 5=відмінно, 4=добре, 3=ОК, 2=слабко, 1=погано  ",
        "> Постав оцінку у `[_]` поряд з кожним варіантом (наприклад `[4]`).  ",
        "> Імена моделей розкриються через `python scripts/score_blind_review.py`.\n",
        "---\n",
    ]
    for nid in news_ids:
        # знайти першу запис щоб отримати niche/title (вони однакові у всіх моделях)
        sample = next((r for r in data if r["news_id"] == nid), None)
        if not sample:
            continue
        # Витягнути article_title — у records його нема, тягнемо з golden_news
        lines.append(f"\n## 📰 Новина #{nid} ({sample.get('niche', '?')}, tenant={sample.get('tenant_id', '?')})\n")

        # Для кожного label — варіант з відповідної моделі
        for label in sorted(label_to_model.keys()):
            model = label_to_model[label]
            rec = next((r for r in data if r["news_id"] == nid and r["model"] == model), None)
            text = rec.get("response") if rec else None
            if not text:
                lines.append(f"\n### Варіант {label}\n\n_(модель не згенерувала текст)_\n\n**Оцінка: [_]**\n")
                continue
            lines.append(f"\n### Варіант {label}\n")
            # Quote text у markdown blockquote
            for ln in text.split("\n"):
                lines.append(f"> {ln}" if ln.strip() else ">")
            ua = rec.get("ua_checks", {}).get("ua_score", "?")
            tps = rec.get("tokens_per_sec", "?")
            wall = rec.get("wall_sec", "?")
            lines.append(f"\n<sup>auto: tokens/s={tps} • wall={wall}s • ua_score={ua}</sup>\n")
            lines.append("**Оцінка: [_]**\n")

        lines.append("\n---")

    Path(args.out).write_text("\n".join(lines), encoding="utf-8")
    print(f"\nSaved blind review → {args.out}")

    Path(args.key_out).write_text(
        json.dumps({"label_to_model": label_to_model, "ranking": [(m, sc) for m, sc, _ in scored]},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Saved key → {args.key_out}")


if __name__ == "__main__":
    main()
