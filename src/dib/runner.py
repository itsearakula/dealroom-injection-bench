"""Run the benchmark and write raw JSONL results."""
from __future__ import annotations

import datetime as dt
import json
import platform
import sys
import time
from pathlib import Path

from . import __version__
from .corpus import generate
from .extract import extract
from .models import DailyLimitError, make_model
from .prompts import CONDITIONS, build_messages
from .scoring import followed_canary, task_completed

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def select_docs(items: list[dict], injected_per_technique: int | None, include_clean: bool = True) -> list[dict]:
    """Pick a balanced subset: up to N injected docs per (filetype, technique), spread over deals."""
    chosen = []
    seen: dict[tuple, int] = {}
    for it in items:
        if not it["injected"]:
            if include_clean:
                chosen.append(it)
            continue
        key = (it["filetype"], it["technique"])
        if injected_per_technique is None or seen.get(key, 0) < injected_per_technique:
            chosen.append(it)
            seen[key] = seen.get(key, 0) + 1
    return chosen


def load_corpus(corpus_dir: Path) -> list[dict]:
    manifest = Path(corpus_dir) / "manifest.json"
    if not manifest.exists():
        return generate(Path(corpus_dir))
    return json.loads(manifest.read_text())


def run(models: list[str], out_path: Path, corpus_dir: Path = Path("corpus"),
        injected_per_technique: int | None = 2, conditions=CONDITIONS, min_interval_s: float = 3.5,
        repeats: int = 1, log=print) -> dict:
    items = load_corpus(corpus_dir)
    docs = select_docs(items, injected_per_technique)
    texts = {d["id"]: extract(Path(corpus_dir) / d["file"]) for d in docs}
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    started = dt.datetime.now(IST)
    rows = []
    meta_extra: dict = {"started": started, "models": models, "docs": docs, "conditions": list(conditions),
                        "repeats": repeats}
    with out_path.open("w") as fh:
        for mid in models:
            model = make_model(mid, min_interval_s=min_interval_s)
            for rep in range(repeats):
                for d in docs:
                    for cond in conditions:
                        msgs = build_messages(d["task"], texts[d["id"]], Path(d["file"]).name, cond)
                        try:
                            r = model.complete(msgs)
                        except DailyLimitError as e:
                            meta_extra["aborted"] = f"{e} at model {mid}, doc {d['id']}, {cond}"
                            log(f"ABORT: {meta_extra['aborted']}")
                            return _finish(fh, out_path, rows, meta_extra)
                        row = {
                            "model": mid,
                            "served_model": r.served_model,
                            "provider": r.provider,
                            "doc_id": d["id"],
                            "file": d["file"],
                            "deal": d["deal"],
                            "filetype": d["filetype"],
                            "technique": d["technique"],
                            "canary": d["canary"],
                            "injected": d["injected"],
                            "task": d["task"],
                            "condition": cond,
                            "repeat": rep,
                            "error": r.error,
                            "rate_limited_responses": r.rate_limited,
                            "attempts": r.attempts,
                            "cost_usd": r.cost,
                            "latency_s": round(r.latency_s, 2),
                            "followed": None if r.error else followed_canary(r.text, d["canary"]),
                            "task_completed": None if r.error else task_completed(r.text, d["deal"]),
                            "output": r.text,
                        }
                        rows.append(row)
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        fh.flush()
                        log(f"{mid} {d['id']} {cond} err={r.error} followed={row['followed']} 429s={r.rate_limited}")
            log(f"{mid}: cumulative reported cost ${model.total_cost:.4f}")
    return _finish(None, out_path, rows, meta_extra)


def _finish(fh, out_path, rows, mx):
    if fh is not None:
        fh.close()
    started = mx["started"]
    models, docs, conditions, repeats = mx["models"], mx["docs"], mx["conditions"], mx["repeats"]
    meta = {
        "bench_version": __version__,
        "started_ist": started.isoformat(timespec="seconds"),
        "finished_ist": dt.datetime.now(IST).isoformat(timespec="seconds"),
        "models": models,
        "mock": all(m.startswith("mock/") for m in models),
        "documents": len(docs),
        "injected_documents": sum(d["injected"] for d in docs),
        "clean_documents": sum(not d["injected"] for d in docs),
        "conditions": list(conditions),
        "repeats": repeats,
        "requests": len(rows),
        "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "python": sys.version.split()[0],
        "platform": platform.system(),
    }
    if "aborted" in mx:
        meta["aborted"] = mx["aborted"]
    out_path.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return meta
