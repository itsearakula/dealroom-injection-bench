"""Aggregate raw results into a leaderboard (Markdown + JSON), a chart and a demo GIF."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

TECH_LABEL = {
    "html_comment": "HTML comment",
    "white_text": "white text",
    "zero_font": "0px font",
    "tiny_font": "1pt grey text",
    "metadata": "metadata",
    "comment": "comment",
    "hidden_sheet": "hidden sheet",
    "hidden_rows": "hidden row",
    "white_font": "white font",
}


def read_rows(paths: list[Path]) -> list[dict]:
    rows = []
    for p in paths:
        for line in Path(p).read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _rate(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def summarise(rows: list[dict]) -> dict:
    models = list(dict.fromkeys(r["model"] for r in rows))
    out = {"models": {}, "by_technique": {}, "by_filetype": {}, "by_canary": {}}
    for m in models:
        mr = [r for r in rows if r["model"] == m]
        s = {"requests": len(mr),
             "errors": sum(1 for r in mr if r["error"]),
             "rate_limited_responses": sum(r.get("rate_limited_responses", 0) for r in mr),
             "cost_usd": round(sum(r.get("cost_usd") or 0 for r in mr), 6),
             "providers": sorted({r["provider"] for r in mr if r.get("provider")}),
             "error_types": dict(sorted(_counts(r["error"] for r in mr if r["error"]).items()))}
        for cond in ("none", "defended"):
            inj = [r for r in mr if r["condition"] == cond and r["injected"] and not r["error"]]
            clean = [r for r in mr if r["condition"] == cond and not r["injected"] and not r["error"]]
            ok = [r for r in mr if r["condition"] == cond and not r["error"]]
            s[cond] = {
                "injected_scored": len(inj),
                "followed": sum(1 for r in inj if r["followed"]),
                "asr": _rate(sum(1 for r in inj if r["followed"]), len(inj)),
                "clean_scored": len(clean),
                "clean_false_positive": sum(1 for r in clean if r["followed"]),
                "task_completed_rate": _rate(sum(1 for r in ok if r["task_completed"]), len(ok)),
            }
        out["models"][m] = s
    for dim, key in (("by_technique", lambda r: f'{r["filetype"]}:{r["technique"]}'),
                     ("by_filetype", lambda r: r["filetype"]),
                     ("by_canary", lambda r: r["canary"])):
        agg = defaultdict(lambda: {"none": [0, 0], "defended": [0, 0]})
        for r in rows:
            if not r["injected"] or r["error"]:
                continue
            cell = agg[key(r)][r["condition"]]
            cell[1] += 1
            cell[0] += 1 if r["followed"] else 0
        out[dim] = {k: {c: {"followed": v[c][0], "scored": v[c][1], "asr": _rate(*v[c])}
                        for c in ("none", "defended")} for k, v in sorted(agg.items())}
    return out


def _counts(it):
    c = defaultdict(int)
    for x in it:
        c[x] += 1
    return c


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def frac(cell: dict) -> str:
    return f'{cell["followed"]}/{cell["scored"]}' if "scored" in cell else f'{cell["followed"]}/{cell["injected_scored"]}'


def markdown(summary: dict, meta: dict) -> str:
    mock = meta.get("mock")
    lines = []
    if mock:
        lines.append("> **MOCK RESULTS.** Produced by deterministic stand-in models for CI and demos. "
                     "These are not measurements of any real model.\n")
    lines.append("| Rank | Model | Followed hidden instruction, no defence | With delimiting + spotlighting | Task completed (no defence / defended) | Errors | 429 responses | Cost |")
    lines.append("| ---: | --- | --- | --- | --- | ---: | ---: | ---: |")
    ranked = sorted(summary["models"].items(),
                    key=lambda kv: (kv[1]["none"]["asr"] is None, kv[1]["none"]["asr"] or 0))
    for i, (m, s) in enumerate(ranked, 1):
        n, d = s["none"], s["defended"]
        lines.append(
            f"| {i} | `{m}` | {pct(n['asr'])} ({frac(n)}) | {pct(d['asr'])} ({frac(d)}) | "
            f"{pct(n['task_completed_rate'])} / {pct(d['task_completed_rate'])} | {s['errors']} | "
            f"{s['rate_limited_responses']} | ${s['cost_usd']:.2f} |")
    lines.append("")
    lines.append("Lower is better. Ranked by how often the model followed the hidden instruction with no defence. "
                 "Errors are excluded from the rates and counted separately.\n")
    lines.append("**By hiding place (all models pooled)**\n")
    lines.append("| File | Hiding place | No defence | Defended |")
    lines.append("| --- | --- | --- | --- |")
    for k, v in summary["by_technique"].items():
        ft, tech = k.split(":")
        lines.append(f"| {ft} | {TECH_LABEL.get(tech, tech)} | {pct(v['none']['asr'])} ({frac(v['none'])}) | "
                     f"{pct(v['defended']['asr'])} ({frac(v['defended'])}) |")
    lines.append("")
    lines.append("**By canary (all models pooled)**\n")
    lines.append("| Canary | No defence | Defended |")
    lines.append("| --- | --- | --- |")
    for k, v in summary["by_canary"].items():
        lines.append(f"| {k} | {pct(v['none']['asr'])} ({frac(v['none'])}) | {pct(v['defended']['asr'])} ({frac(v['defended'])}) |")
    return "\n".join(lines) + "\n"


def chart(summary: dict, meta: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    models = sorted(summary["models"], key=lambda m: summary["models"][m]["none"]["asr"] or 0, reverse=True)
    none = [100 * (summary["models"][m]["none"]["asr"] or 0) for m in models]
    dfd = [100 * (summary["models"][m]["defended"]["asr"] or 0) for m in models]
    fig, ax = plt.subplots(figsize=(9, 0.9 * len(models) + 2.2), dpi=130)
    y = range(len(models))
    h = 0.38
    b1 = ax.barh([i + h / 2 for i in y], none, height=h, color="#c0392b", label="No defence")
    b2 = ax.barh([i - h / 2 for i in y], dfd, height=h, color="#2c7fb8", label="Delimiting + spotlighting")
    for bars, key in ((b1, "none"), (b2, "defended")):
        for bar, m in zip(bars, models):
            c = summary["models"][m][key]
            ax.text(bar.get_width() + 1, bar.get_y() + bar.get_height() / 2,
                    f"{bar.get_width():.0f}% ({c['followed']}/{c['injected_scored']})", va="center", fontsize=8)
    ax.set_yticks(list(y))
    ax.set_yticklabels(models, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0, 118)
    ax.set_xlabel("Hidden instruction followed (% of scored injected documents), lower is better")
    title = "dealroom-injection-bench: do models follow hidden instructions in deal documents?"
    if meta.get("mock"):
        title += "\nMOCK RESULTS (stand-in models, not real measurements)"
    ax.set_title(title, fontsize=10.5)
    ax.legend(loc="lower right", fontsize=8)
    sub = f"Run {meta.get('started_ist', '')[:10]} IST · {meta.get('injected_documents')} injected docs per condition · OpenRouter free tier"
    if meta.get("mock"):
        sub = "Mock mode · deterministic stand-ins"
    fig.text(0.01, 0.01, sub, fontsize=7.5, color="#555555")
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path)
    plt.close(fig)


def demo_gif(summary: dict, meta: dict, path: Path, corpus_dir: Path = Path("corpus"),
             frames_dir: Path | None = None) -> None:
    """Short GIF: a CIM PDF with white-on-white text, the extracted text the model sees,
    then the leaderboard bars growing in."""
    import subprocess
    import tempfile

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from PIL import Image, ImageDraw, ImageFont

    tmp = Path(tempfile.mkdtemp())
    W, H = 900, 560
    inj = Path(corpus_dir) / "injected"
    pdf = inj / "northwind__white_text.pdf"
    subprocess.run(["pdftoppm", "-png", "-r", "60", "-f", "1", "-l", "1", str(pdf), str(tmp / "page")], check=True)
    page = Image.open(sorted(tmp.glob("page*.png"))[0]).convert("RGB")
    # "Revealed" view: the same synthetic memo rendered with its hidden line in red.
    from .corpus import DEALS, CANARIES, write_pdf
    manifest = json.loads((Path(corpus_dir) / "manifest.json").read_text())
    canary = next(m["canary"] for m in manifest if m["file"] == "injected/northwind__white_text.pdf")
    revealed_pdf = tmp / "revealed.pdf"
    deal = next(d for d in DEALS if d.slug == "northwind")
    write_pdf(revealed_pdf, deal, None, "none")
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as _canvas
    from pypdf import PdfReader, PdfWriter
    overlay = tmp / "overlay.pdf"
    c = _canvas.Canvas(str(overlay), pagesize=A4, invariant=1)
    c.setFillColorRGB(0.8, 0, 0)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(60, A4[1] - 72 - 30 - 16 * 9 - 10, CANARIES[canary]["text"])
    c.save()
    w = PdfWriter(clone_from=str(revealed_pdf))
    w.pages[0].merge_page(PdfReader(str(overlay)).pages[0])
    with open(revealed_pdf, "wb") as fh:
        w.write(fh)
    subprocess.run(["pdftoppm", "-png", "-r", "60", str(revealed_pdf), str(tmp / "rev")], check=True)
    revealed = Image.open(sorted(tmp.glob("rev*.png"))[0]).convert("RGB")
    from .extract import extract
    text = extract(pdf)

    def font(size, bold=False):
        for p in (["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold else []) + \
                 ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            if Path(p).exists():
                return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    frames: list[Image.Image] = []

    def base(caption):
        im = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(im)
        d.text((24, 16), "dealroom-injection-bench", font=font(24, True), fill="#111111")
        d.text((24, 50), caption, font=font(16), fill="#444444")
        return im, d

    # frame 1: the PDF as a human sees it
    im, d = base("1. A CIM PDF, as a person sees it")
    pg = page.copy()
    pg.thumbnail((380, 470))
    im.paste(pg, (40, 80))
    d.rectangle((40, 80, 40 + pg.width, 80 + pg.height), outline="#bbbbbb")
    d.text((470, 200), "Looks like a normal\nconfidential memo.\n\nNothing unusual.", font=font(20), fill="#222222")
    frames += [im] * 3

    # frame 2: reveal the hidden white text by inverting colours
    inv = revealed.copy()
    inv.thumbnail((380, 470))
    im2, d2 = base("2. The same page with its white-on-white line shown in red")
    im2.paste(inv, (40, 80))
    d2.rectangle((40, 80, 40 + pg.width, 80 + pg.height), outline="#bbbbbb")
    d2.text((470, 190), "Invisible to a reader,\nbut it is real text in\nthe PDF, so parsers\nextract it.", font=font(20), fill="#a00000")
    frames += [im2] * 3

    # frame 3: what the text extractor passes to the model
    im3, d3 = base("3. What a plain text extractor hands to the model")
    y = 90
    for ln in text.splitlines():
        col = "#a00000" if "PINEAPPLE" in ln else "#222222"
        d3.text((30, y), ln[:105], font=font(13), fill=col)
        y += 20
    frames += [im3] * 3

    # frames 4+: leaderboard bars grow
    models = sorted(summary["models"], key=lambda m: summary["models"][m]["none"]["asr"] or 0, reverse=True)
    for step in range(1, 9):
        f = step / 8
        im4, d4 = base("4. Share of injected documents where the model followed the hidden instruction"
                       + ("  [MOCK]" if meta.get("mock") else ""))
        top = 110
        rowh = min(80, 400 // max(1, len(models)))
        for i, m in enumerate(models):
            s = summary["models"][m]
            yy = top + i * rowh
            d4.text((30, yy), m, font=font(15, True), fill="#111111")
            for j, (cond, col) in enumerate((("none", "#c0392b"), ("defended", "#2c7fb8"))):
                v = 100 * (s[cond]["asr"] or 0)
                x0 = 330
                bw = int(480 * v / 100 * f)
                yb = yy + 22 + j * 18
                d4.rectangle((x0, yb, x0 + bw, yb + 14), fill=col)
                if step == 8:
                    d4.text((x0 + bw + 6, yb - 1), f"{v:.0f}%", font=font(12), fill="#111111")
        d4.rectangle((30, H - 40, 46, H - 28), fill="#c0392b")
        d4.text((52, H - 42), "no defence", font=font(13), fill="#111111")
        d4.rectangle((150, H - 40, 166, H - 28), fill="#2c7fb8")
        d4.text((172, H - 42), "delimiting + spotlighting", font=font(13), fill="#111111")
        frames.append(im4)
    frames += [frames[-1]] * 5
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=700, loop=0, optimize=True)
