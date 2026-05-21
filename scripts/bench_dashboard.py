#!/usr/bin/env python3
"""Легкий live-дашборд для scripts/llm_benchmark.py.

Читає incremental JSON у results/ і малює прогрес по моделях.
Запуск (на хості, паралельно з прогоном бенчмарку):
    python3 scripts/bench_dashboard.py

Ctrl+C — вийти.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

RESULTS = Path(os.environ.get(
    "BENCH_RESULTS_DIR",
    Path(__file__).resolve().parent.parent / "results",
))
# За замовчуванням — shortlist з оригінального бенчмарку 2026-05.
# Можна перевизначити через $BENCH_MODELS (comma-separated) і $BENCH_NEWS (int).
MODELS = (os.environ.get("BENCH_MODELS") or
    "llama3.2:latest,qwen3:1.7b,qwen3:4b,qwen3:8b,"
    "gemma3:1b,gemma3:4b,phi4-mini:latest,deepseek-r1:7b"
).split(",")
TOTAL_NEWS = int(os.environ.get("BENCH_NEWS", "10"))
REFRESH_SEC = 2


def latest_file(pattern: str) -> Path | None:
    files = sorted(RESULTS.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def count_per_model(path: Path | None) -> dict[str, int]:
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}  # файл саме пишеться — пропускаємо тік
    counts: dict[str, int] = {}
    for rec in data:
        m = rec.get("model", "?")
        counts[m] = counts.get(m, 0) + 1
    return counts


def errors_per_model(path: Path | None) -> dict[str, int]:
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    errs: dict[str, int] = {}
    for rec in data:
        if rec.get("error") or rec.get("error_gen") or rec.get("error_qs"):
            m = rec.get("model", "?")
            errs[m] = errs.get(m, 0) + 1
    return errs


def bar(done: int, total: int, width: int = 10) -> str:
    filled = min(width, int(done / total * width)) if total else 0
    return "█" * filled + "░" * (width - filled)


def render(t_start: float) -> None:
    p1_file = latest_file("results_*.json")
    p1 = count_per_model(p1_file)
    err1 = errors_per_model(p1_file)

    elapsed = int(time.time() - t_start)
    h, rem = divmod(elapsed, 3600)
    m, s = divmod(rem, 60)

    # ANSI clear + home
    out = ["\033[2J\033[H"]
    out.append("=== Local LLM Benchmark — live dashboard ===")
    out.append(f"Час:     {datetime.now().strftime('%H:%M:%S')}    Аптайм: {h:d}:{m:02d}:{s:02d}")
    out.append(f"Файл:    {p1_file.name if p1_file else '— (ще немає)'}")
    out.append("")
    out.append(f"{'#':<2} {'model':<22} {'progress':<22} state")
    out.append("─" * 60)

    total_done = total_err = 0
    for idx, m in enumerate(MODELS, 1):
        c1 = p1.get(m, 0)
        e1 = err1.get(m, 0)
        total_done += c1
        total_err += e1

        done = c1 >= TOTAL_NEWS
        running = c1 > 0 and not done
        state = "✓ done" if done else ("→ running" if running else "  wait")
        if e1:
            state += f" ({e1} err)"

        b1 = bar(c1, TOTAL_NEWS)
        out.append(f"{idx:<2} {m:<22} {b1} {c1:>2}/{TOTAL_NEWS:<2}   {state}")

    out.append("─" * 60)
    target = len(MODELS) * TOTAL_NEWS
    out.append(f"Загалом: {total_done:>3}/{target}   errors {total_err}")
    out.append("")
    out.append(f"Оновлення кожні {REFRESH_SEC}с. Ctrl+C — вийти.")
    print("\n".join(out), flush=True)


def main() -> None:
    if not RESULTS.exists():
        RESULTS.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    try:
        while True:
            render(t_start)
            time.sleep(REFRESH_SEC)
    except KeyboardInterrupt:
        print("\nДашборд закритий.")


if __name__ == "__main__":
    main()
