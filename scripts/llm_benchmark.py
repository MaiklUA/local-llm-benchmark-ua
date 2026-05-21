"""Local LLM Benchmark — Pass 1: raw Ollama API.

Прогон серії моделей через `/api/generate` на golden-наборі новин. Збирає:
- tokens_per_sec, prompt_eval_tps, total_dur, load_dur
- RAM peak (host + ollama container, якщо доступне)
- response_chars, json_valid
- UA rule-based чеки (cyrillic_ratio, ua_letters, foreign_garbage, sentence_sanity)

Reproducibility: seed=42, temperature=0.3, num_predict=600, keep_alive=0
(модель вивантажується між викликами — RAM peak коректний).

Resume: --resume сканує існуючі results/*.json і пропускає (model, news_id) пари
які вже зроблені успішно. Витримує VM-крашi (atomic fsync write).

Usage:
    python scripts/llm_benchmark.py \\
        --ollama http://localhost:11434 \\
        --models gemma3:4b,qwen3:1.7b \\
        --golden golden/golden_news.json \\
        --out results/

    # resume після VM crash:
    python scripts/llm_benchmark.py --resume --models gemma3:4b ...
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx

try:
    import psutil  # опц.: host RAM peak; без нього беремо тільки ollama container RAM
    _HAS_PSUTIL = True
except ImportError:
    psutil = None  # type: ignore
    _HAS_PSUTIL = False


# ─── Константи ────────────────────────────────────────────────────────────────

SEED = 42
TEMPERATURE = 0.3
NUM_PREDICT = 600
REQUEST_TIMEOUT = 600.0  # повільні моделі (phi4-mini ~110с/новина) + safety margin

logger = logging.getLogger(__name__)


# ─── UA rule-based checks ─────────────────────────────────────────────────────

_CYRILLIC = set("абвгдеєжзиіїйклмнопрстуфхцчшщьюяАБВГДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ")
_UA_ONLY_LETTERS = set("їєіґЇЄІҐ")
_FOREIGN_SCRIPTS = re.compile(r"[一-鿿؀-ۿ֐-׿぀-ゟ゠-ヿ]")
_UA_STOPWORDS = {
    "що", "це", "не", "як", "для", "при", "по", "від", "до", "у", "в", "з",
    "на", "за", "та", "і", "й", "або", "але", "якщо", "коли", "де", "хто",
    "так", "ні", "є", "був", "була", "було", "були", "буде", "буду",
}


def ua_checks(text: str) -> dict:
    """7 rule-based чеків якості українського тексту."""
    if not text or not text.strip():
        return {
            "cyrillic_ratio": 0.0, "ua_letters_count": 0,
            "stopword_density": 0.0, "foreign_garbage_chars": 0,
            "sentence_count": 0, "avg_words_per_sentence": 0.0,
            "punctuation_balanced": True, "ua_score": 0.0,
        }

    letters = [c for c in text if c.isalpha()]
    n_letters = len(letters)
    if n_letters == 0:
        cyrillic_ratio = 0.0
    else:
        cyrillic_ratio = sum(1 for c in letters if c in _CYRILLIC) / n_letters

    ua_letters_count = sum(1 for c in text if c in _UA_ONLY_LETTERS)
    foreign_garbage_chars = len(_FOREIGN_SCRIPTS.findall(text))

    words = re.findall(r"[\w’ʼ']+", text.lower())
    n_words = len(words)
    stopword_density = (
        sum(1 for w in words if w in _UA_STOPWORDS) / n_words if n_words else 0.0
    )

    sentences = [s.strip() for s in re.split(r"[.!?]+", text) if s.strip()]
    sentence_count = len(sentences)
    avg_words_per_sentence = (
        sum(len(re.findall(r"\w+", s)) for s in sentences) / sentence_count
        if sentence_count else 0.0
    )

    punctuation_balanced = (
        text.count("«") == text.count("»")
        and text.count("(") == text.count(")")
        and text.count('"') % 2 == 0
    )

    # Combined UA score (0-1)
    ua_score = (
        min(cyrillic_ratio / 0.85, 1.0) * 0.30
        + min(ua_letters_count / 3, 1.0) * 0.20
        + min(stopword_density / 0.10, 1.0) * 0.20
        + (1.0 if foreign_garbage_chars == 0 else 0.0) * 0.15
        + (1.0 if 5 <= avg_words_per_sentence <= 30 else 0.5) * 0.10
        + (1.0 if punctuation_balanced else 0.0) * 0.05
    )

    return {
        "cyrillic_ratio": round(cyrillic_ratio, 3),
        "ua_letters_count": ua_letters_count,
        "stopword_density": round(stopword_density, 3),
        "foreign_garbage_chars": foreign_garbage_chars,
        "sentence_count": sentence_count,
        "avg_words_per_sentence": round(avg_words_per_sentence, 1),
        "punctuation_balanced": punctuation_balanced,
        "ua_score": round(ua_score, 3),
    }


# ─── RAM monitor ──────────────────────────────────────────────────────────────

class RAMMonitor:
    """Знімає RAM кожні 500ms у окремому потоці. Host + Ollama container."""

    def __init__(self, ollama_container: str | None = None) -> None:
        self.ollama_container = ollama_container
        self.peak_host_mb = 0.0
        self.ollama_mb = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def finish(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stop.is_set():
            if _HAS_PSUTIL:
                used = psutil.virtual_memory().used / (1024 * 1024)
                self.peak_host_mb = max(self.peak_host_mb, used)
            ollama_mb = self._snapshot_ollama_mb()
            if ollama_mb > self.ollama_mb:
                self.ollama_mb = ollama_mb
            time.sleep(0.5)

    def _snapshot_ollama_mb(self) -> float:
        if not self.ollama_container:
            return 0.0
        try:
            out = subprocess.check_output(
                ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}",
                 self.ollama_container],
                stderr=subprocess.DEVNULL, timeout=2,
            ).decode().strip()
            # "1.2GiB / 8GiB" → 1.2GiB
            mem = out.split(" / ")[0]
            if "GiB" in mem:
                return float(mem.replace("GiB", "")) * 1024
            if "MiB" in mem:
                return float(mem.replace("MiB", ""))
            return 0.0
        except (subprocess.SubprocessError, OSError, ValueError):
            return 0.0


# ─── Pass 1 logic ─────────────────────────────────────────────────────────────

def build_prompt(news: dict) -> str:
    """Простий промпт для бенчмарку — без обгорток продуктового pipeline."""
    title = news.get("article_title", "")
    content = news.get("content_text", "") or ""
    topic = news.get("tenant_topic", "")
    prefix = ""
    return (
        f"{prefix}"
        f"Тема каналу: {topic}\n"
        f"Заголовок новини: {title}\n\n"
        f"Зміст: {content[:3000] if content else '(тільки заголовок)'}\n\n"
        f"Напиши українською короткий пост (3-5 речень, до 600 символів) "
        f"для соцмережі на основі цієї новини."
    )


def try_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except Exception:
        return False


def warmup(model: str, client: httpx.Client) -> None:
    """Перший виклик завантажує модель у RAM — викидаємо метрики."""
    try:
        client.post("/api/generate", json={
            "model": model, "prompt": "Привіт", "stream": False,
            "keep_alive": 0,
            "options": {"num_predict": 5, "seed": SEED},
        }, timeout=REQUEST_TIMEOUT)
    except Exception as e:
        logger.warning("warmup failed for %s: %s", model, e)


def benchmark_news(
    model: str, news: dict, client: httpx.Client, ollama_container: str | None,
) -> dict:
    monitor = RAMMonitor(ollama_container=ollama_container)
    monitor.start()
    started = time.perf_counter()
    record: dict = {
        "model": model, "news_id": news["id"],
        "niche": news.get("niche"), "tenant_id": news.get("tenant_id"),
    }

    prompt = build_prompt(news)
    # qwen3-family: `/no_think` префікс вимикає reasoning-mode (інакше модель
    # витрачає 5000+ токенів на <think>...</think> до фінальної відповіді).
    if model.startswith("qwen3"):
        prompt = "/no_think\n" + prompt

    try:
        resp = client.post("/api/generate", json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "keep_alive": 0,
            "options": {
                "seed": SEED,
                "temperature": TEMPERATURE,
                "num_predict": NUM_PREDICT,
            },
        }, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        monitor.finish()

        eval_dur = data.get("eval_duration", 0) / 1e9
        prompt_eval_dur = data.get("prompt_eval_duration", 0) / 1e9
        eval_count = data.get("eval_count", 0)
        prompt_eval_count = data.get("prompt_eval_count", 0)
        text = data.get("response", "")

        record.update({
            "eval_count": eval_count,
            "prompt_eval_count": prompt_eval_count,
            "tokens_per_sec": round(eval_count / eval_dur, 2) if eval_dur > 0 else 0,
            "prompt_eval_tps": (
                round(prompt_eval_count / prompt_eval_dur, 2)
                if prompt_eval_dur > 0 else 0
            ),
            "total_dur_sec": round(data.get("total_duration", 0) / 1e9, 2),
            "eval_dur_sec": round(eval_dur, 2),
            "load_dur_sec": round(data.get("load_duration", 0) / 1e9, 2),
            "peak_ram_host_mb": round(monitor.peak_host_mb, 1),
            "ram_ollama_mb": round(monitor.ollama_mb, 1),
            "json_valid": try_json(text),
            "response_chars": len(text),
            "response": text,
            "ua_checks": ua_checks(text),
            "wall_sec": round(time.perf_counter() - started, 2),
        })
    except Exception as e:
        monitor.finish()
        record["error"] = f"{type(e).__name__}: {e}"
        record["wall_sec"] = round(time.perf_counter() - started, 2)
    return record


# ─── Atomic JSON write (VM-crash safe) ────────────────────────────────────────

def atomic_dump(path: Path, records: list[dict]) -> None:
    """Atomic write: tmp → fsync(data) → fsync(dir) → os.replace.

    Захист від крашу системи посередині запису (інакше write_text
    лишає inode+size без даних → файл стає бінарним сміттям).
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    os.replace(tmp, path)


def load_done_pairs(results_dir: Path, skip_errors: bool) -> set[tuple[str, int]]:
    """Сканує усі попередні results_*.json і повертає (model, news_id) пари
    які вже зроблені. За дефолтом враховує лише УСПІШНІ — помилки повторюються
    (бо вони часто від крашів VM, а не intrinsic фейлів моделі)."""
    done: set[tuple[str, int]] = set()
    for fp in results_dir.glob("results_*.json"):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for r in data:
            err = r.get("error")
            if not err or skip_errors:
                done.add((r["model"], r["news_id"]))
    return done


# ─── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ollama", default=os.environ.get("OLLAMA_URL", "http://localhost:11434"),
                        help="Ollama base URL (default $OLLAMA_URL or http://localhost:11434)")
    parser.add_argument("--ollama-container", default=os.environ.get("OLLAMA_CONTAINER"),
                        help="docker container name для RAM peak (опц., наприклад ainewsbot-ollama-1)")
    parser.add_argument("--models", required=True,
                        help="comma-separated, наприклад: gemma3:4b,qwen3:1.7b,llama3.2")
    parser.add_argument("--golden", default="golden/golden_news.json",
                        help="JSON з новинами (path)")
    parser.add_argument("--out", default="results/",
                        help="директорія для results_*.json")
    parser.add_argument("--limit", type=int, default=None,
                        help="перші N новин з golden")
    parser.add_argument("--news-ids", default=None,
                        help="comma-separated news_id для прогону тільки цих")
    parser.add_argument("--no-warmup", action="store_true",
                        help="skip warmup-call (швидше, але перший replicate шумний)")
    parser.add_argument("--resume", action="store_true",
                        help="Skip успішні (model, news_id) пари з попередніх results/*.json")
    parser.add_argument("--skip-errors", action="store_true",
                        help="При --resume також skip пари з помилками")
    args = parser.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    golden_path = Path(args.golden)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    news_list = json.loads(golden_path.read_text(encoding="utf-8"))
    if args.news_ids:
        wanted = {int(x.strip()) for x in args.news_ids.split(",") if x.strip()}
        news_list = [n for n in news_list if n["id"] in wanted]
    if args.limit:
        news_list = news_list[: args.limit]

    ts = time.strftime("%Y%m%d-%H%M%S")
    log_path = out_dir / f"benchmark_{ts}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"),
                  logging.StreamHandler()],
    )
    logger.info("=== Local LLM Benchmark — Pass 1 ===")
    logger.info("ollama: %s", args.ollama)
    logger.info("models: %s", models)
    logger.info("news: %d", len(news_list))

    done: set[tuple[str, int]] = set()
    if args.resume:
        done = load_done_pairs(out_dir, args.skip_errors)
        logger.info("RESUME: skip %d пар (skip_errors=%s)", len(done), args.skip_errors)

    client = httpx.Client(base_url=args.ollama, timeout=REQUEST_TIMEOUT)
    records: list[dict] = []
    out_path = out_dir / f"results_{ts}.json"
    t_start = time.perf_counter()

    for model in models:
        if not args.no_warmup:
            logger.info("warmup %s ...", model)
            warmup(model, client)

        for news in news_list:
            pair = (model, news["id"])
            if pair in done:
                logger.info("  SKIP %s news_id=%s (already done)", model, news["id"])
                continue
            logger.info("  RUN %s news_id=%s ...", model, news["id"])
            rec = benchmark_news(model, news, client, args.ollama_container)
            records.append(rec)
            atomic_dump(out_path, records)  # incremental save після КОЖНОГО запису
            if "error" in rec:
                logger.warning("    ERR %s", rec["error"])
            else:
                logger.info(
                    "    OK tps=%.1f wall=%.1fs ram_ollama=%.0fMB ua=%.2f",
                    rec.get("tokens_per_sec", 0),
                    rec.get("wall_sec", 0),
                    rec.get("ram_ollama_mb", 0),
                    rec.get("ua_checks", {}).get("ua_score", 0),
                )

    elapsed = time.perf_counter() - t_start
    logger.info("=== DONE %d records in %.1fs (%s) ===", len(records), elapsed, out_path)


if __name__ == "__main__":
    main()
