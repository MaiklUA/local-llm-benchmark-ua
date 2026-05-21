"""Агрегує заповнені оцінки з top4_blind_part{1,2,3}.md → структуровані результати.

Логіка:
1. Читає всі top4_blind_part*.md з reviews/
2. Парсить per-варіант оцінки за 5 критеріями + коментар
3. Розкриває мапінг A/B/C/D → модель з top4_blind_key.json
4. Виводить:
   - Markdown-таблицю per-model avg по 5 критеріях
   - Ranking по загальній оцінці
   - Сильні/слабкі сторони кожної моделі
   - Коментарі згруповані по моделях (для подальшого фіксу промптів)
5. Зберігає JSON з усіма даними у reviews/blind_review_scored.json

Запуск:
    python scripts/score_blind_review.py
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

BENCH_DIR = Path(os.environ.get(
    "REVIEWS_DIR",
    Path(__file__).resolve().parent.parent / "reviews",
))
KEY_PATH = BENCH_DIR / "top4_blind_key.json"
OUT_JSON = BENCH_DIR / "blind_review_scored.json"
OUT_MD = BENCH_DIR / "blind_review_scored.md"

CRITERIA = ["Загальна", "Смисл / факти", "Орфографія / граматика", "Тон / стиль", "Форматування"]
CRIT_SHORT = {
    "Загальна": "overall",
    "Смисл / факти": "semantics",
    "Орфографія / граматика": "orthography",
    "Тон / стиль": "tone",
    "Форматування": "format",
}


def parse_blind_file(path: Path) -> list[dict]:
    """Повертає список {news_id, label, ratings: {crit: int|None}, comment: str}.
    Неоцінені варіанти (всі `[_]`) пропускаються."""
    text = path.read_text(encoding="utf-8")
    out: list[dict] = []
    current_news: int | None = None

    # Розбиваємо по варіантам, зберігаючи перед-секцію
    parts = re.split(r"(?=### Варіант [A-Z])", text)
    for part in parts:
        # Шукаємо news_id у попередньому блоці (## 📰 Новина #NNNN)
        m_news = re.findall(r"## 📰 Новина #(\d+)", part)
        if m_news:
            current_news = int(m_news[-1])

        m_var = re.match(r"### Варіант ([A-Z])", part)
        if not m_var:
            continue
        label = m_var.group(1)

        # Парсимо оцінки
        ratings: dict[str, int | None] = {}
        for crit in CRITERIA:
            # Pattern: "- Загальна: `[4]`" або "- Загальна: `[_]`"
            esc_crit = re.escape(crit)
            m = re.search(rf"- {esc_crit}:\s*`\[([1-5_])\]`", part)
            if m:
                v = m.group(1)
                ratings[crit] = int(v) if v.isdigit() else None
            else:
                ratings[crit] = None

        # Коментар — після "**Коментар / зауваження:**" і ДО наступного блоку
        m_comm = re.search(
            r"\*\*Коментар / зауваження:\*\*\s*(.*?)(?=\n###|\n##|\n---|\n_Кінець|\Z)",
            part,
            re.DOTALL,
        )
        comment = ""
        if m_comm:
            raw = m_comm.group(1).strip()
            # Знімаємо обгортку italic `_( ... )_` або `_..._`
            inner = raw
            if inner.startswith("_(") and inner.endswith(")_"):
                inner = inner[2:-2].strip()
            elif inner.startswith("_") and inner.endswith("_") and len(inner) > 2:
                inner = inner.strip("_").strip()
            # Викидаємо лише точний placeholder
            if inner and inner != "---" and not inner.startswith("вільний опис"):
                comment = inner

        # Якщо ВСІ оцінки None — варіант не заповнений
        if all(v is None for v in ratings.values()):
            continue

        out.append({
            "news_id": current_news,
            "label": label,
            "ratings": ratings,
            "comment": comment,
        })

    return out


def main() -> None:
    if not KEY_PATH.exists():
        raise SystemExit(f"Не знайдено {KEY_PATH}")
    key_data = json.loads(KEY_PATH.read_text(encoding="utf-8"))
    label_to_model: dict[str, str] = key_data["label_to_model"]

    all_records: list[dict] = []
    for path in sorted(BENCH_DIR.glob("top4_blind_part*.md")):
        recs = parse_blind_file(path)
        for r in recs:
            r["model"] = label_to_model.get(r["label"], "?")
        all_records.extend(recs)
        print(f"  {path.name}: {len(recs)} заповнених варіантів")

    if not all_records:
        print()
        print("⚠️  Жодного заповненого варіанту не знайдено. Заповни хоча б одну оцінку у top4_blind_part*.md.")
        return

    # Агрегація per-model per-criterion
    by_model: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    comments_by_model: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for r in all_records:
        for crit, val in r["ratings"].items():
            if val is not None:
                by_model[r["model"]][crit].append(val)
        if r["comment"]:
            comments_by_model[r["model"]].append((r["news_id"], r["comment"]))

    # Average per model per criterion
    summary: dict[str, dict] = {}
    for m, crits in by_model.items():
        summary[m] = {}
        for crit in CRITERIA:
            vals = crits.get(crit, [])
            summary[m][crit] = {
                "avg": round(mean(vals), 2) if vals else None,
                "std": round(stdev(vals), 2) if len(vals) > 1 else 0,
                "n": len(vals),
                "min": min(vals) if vals else None,
                "max": max(vals) if vals else None,
            }

    # Ranking по "Загальна"
    ranking = sorted(
        ((m, summary[m]["Загальна"]["avg"] or 0) for m in summary),
        key=lambda x: x[1],
        reverse=True,
    )

    # === Markdown report ===
    lines = ["# Blind review — зведення\n"]
    lines.append(f"_Опрацьовано: {len(all_records)} варіантів з {len(set(r['news_id'] for r in all_records))} новин._\n")
    lines.append("\n## Ranking (за середньою Загальною оцінкою)\n")
    lines.append("| Місце | Модель | Загальна | Семантика | Орфо | Тон | Форматування |")
    lines.append("|---|---|---|---|---|---|---|")
    for idx, (m, sc) in enumerate(ranking, 1):
        s = summary[m]
        row = f"| {idx} | **{m}** | {sc:.2f} |"
        for crit in ["Смисл / факти", "Орфографія / граматика", "Тон / стиль", "Форматування"]:
            avg = s[crit]["avg"]
            row += f" {avg:.2f} |" if avg is not None else " — |"
        lines.append(row)

    lines.append("\n## Сильні / слабкі сторони (відносно середнього по 4 моделях)\n")
    # Середнє per-criterion across всіх моделей
    crit_avg_overall = {}
    for crit in CRITERIA:
        all_vals = []
        for m in summary:
            v = summary[m][crit]["avg"]
            if v is not None:
                all_vals.append(v)
        crit_avg_overall[crit] = mean(all_vals) if all_vals else 0

    for m in [m for m, _ in ranking]:
        lines.append(f"### {m}")
        strengths, weaknesses = [], []
        for crit in CRITERIA:
            v = summary[m][crit]["avg"]
            if v is None:
                continue
            diff = v - crit_avg_overall[crit]
            if diff >= 0.5:
                strengths.append(f"**{crit}** ({v:.2f}, +{diff:.2f})")
            elif diff <= -0.5:
                weaknesses.append(f"**{crit}** ({v:.2f}, {diff:+.2f})")
        if strengths:
            lines.append("- 💪 Сильні: " + ", ".join(strengths))
        if weaknesses:
            lines.append("- 🔻 Слабкі: " + ", ".join(weaknesses))
        if not strengths and not weaknesses:
            lines.append("- _(близько до середнього)_")
        lines.append("")

    # Коментарі
    lines.append("## Коментарі (для покращення промптів / моделей)\n")
    for m, _ in ranking:
        comms = comments_by_model.get(m, [])
        if not comms:
            continue
        lines.append(f"### {m}\n")
        for nid, comm in sorted(comms):
            lines.append(f"- **news #{nid}:** {comm}")
        lines.append("")

    # Деталі per-criterion з std/min/max
    lines.append("## Детальна статистика per-критерій\n")
    lines.append("| Модель | Критерій | avg | std | min | max | n |")
    lines.append("|---|---|---|---|---|---|---|")
    for m, _ in ranking:
        for crit in CRITERIA:
            s = summary[m][crit]
            if s["avg"] is None:
                continue
            lines.append(f"| {m} | {crit} | {s['avg']:.2f} | {s['std']:.2f} | {s['min']} | {s['max']} | {s['n']} |")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n📄 Markdown звіт: {OUT_MD}")

    # JSON для дальшої обробки
    OUT_JSON.write_text(
        json.dumps({
            "summary": summary,
            "ranking": ranking,
            "records": all_records,
            "comments_by_model": {m: [{"news_id": nid, "text": c} for nid, c in cs] for m, cs in comments_by_model.items()},
            "label_to_model": label_to_model,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"📊 JSON дані: {OUT_JSON}")

    print()
    print("=== Quick ranking ===")
    for idx, (m, sc) in enumerate(ranking, 1):
        print(f"  {idx}. {m:<22} avg={sc:.2f}")


if __name__ == "__main__":
    main()
