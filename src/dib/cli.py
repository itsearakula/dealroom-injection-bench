"""Command-line interface: dib generate | run | report."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .corpus import generate

DEFAULT_FREE_MODELS = [
    "z-ai/glm-5.3:free",
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "google/gemma-4-26b-a4b-it:free",
]
MOCK_MODELS = ["mock/gullible", "mock/average", "mock/careful"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dib", description="dealroom-injection-bench")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="generate the synthetic corpus")
    g.add_argument("--out", default="corpus")

    r = sub.add_parser("run", help="run the benchmark")
    r.add_argument("--models", nargs="+", help="OpenRouter ':free' model ids (default: 4 free models)")
    r.add_argument("--mock", action="store_true", help="use deterministic mock models (no network)")
    r.add_argument("--out", default="results/run.jsonl")
    r.add_argument("--corpus", default="corpus")
    r.add_argument("--per-technique", type=int, default=2,
                   help="injected docs per (file type, hiding place); 0 = all")
    r.add_argument("--min-interval", type=float, default=3.5, help="seconds between API requests")
    r.add_argument("--repeats", type=int, default=1)

    p = sub.add_parser("report", help="build leaderboard, chart and GIF from raw results")
    p.add_argument("results", nargs="+")
    p.add_argument("--out-dir", default="results")
    p.add_argument("--assets-dir", default=None, help="also write leaderboard.png and demo.gif here")
    p.add_argument("--corpus", default="corpus")
    p.add_argument("--name", default="leaderboard")

    a = ap.parse_args(argv)
    if a.cmd == "generate":
        items = generate(Path(a.out))
        print(f"wrote {len(items)} documents to {a.out}")
        return 0
    if a.cmd == "run":
        from .runner import run
        models = MOCK_MODELS if a.mock else (a.models or DEFAULT_FREE_MODELS)
        if not a.mock:
            bad = [m for m in models if not m.endswith(":free")]
            if bad:
                print(f"refusing non-free models: {bad}", file=sys.stderr)
                return 2
        meta = run(models, Path(a.out), Path(a.corpus),
                   injected_per_technique=None if a.per_technique == 0 else a.per_technique,
                   min_interval_s=a.min_interval, repeats=a.repeats)
        print(json.dumps(meta, indent=2))
        return 1 if meta.get("aborted") else 0
    if a.cmd == "report":
        from .report import chart, demo_gif, markdown, read_rows, summarise
        paths = [Path(x) for x in a.results]
        rows = read_rows(paths)
        meta = json.loads(paths[0].with_suffix(".meta.json").read_text())
        s = summarise(rows)
        out = Path(a.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{a.name}.md").write_text(markdown(s, meta))
        (out / f"{a.name}.json").write_text(json.dumps({"meta": meta, "summary": s}, indent=2) + "\n")
        chart(s, meta, out / f"{a.name}.png")
        if a.assets_dir:
            ad = Path(a.assets_dir)
            ad.mkdir(parents=True, exist_ok=True)
            chart(s, meta, ad / "leaderboard.png")
            demo_gif(s, meta, ad / "demo.gif", Path(a.corpus))
        print(markdown(s, meta))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
