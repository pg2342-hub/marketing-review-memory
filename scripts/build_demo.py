"""Build docs/index.html from results/packets.json and results/summary.json.

    python scripts/build_demo.py
    python ../build-standards/templates/demo_chrome.py docs/index.html --repo marketing-review-memory
"""

from __future__ import annotations

import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "marketing-review-memory"

CAT_NAMES = {
    "R1": "Company presented as insured",
    "R2": "Insured bank not named",
    "R3": "Uninsured product presented as covered",
    "R4": "Coverage overstated",
    "R5": "FDIC affiliation implied",
    "R6": "Required conditions left out",
}


def esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def timeline_svg(packets: list[dict]) -> str:
    """One column per case in date order: memory size as a bar, and two squares for full-reason match."""
    viol = [p for p in packets if p["case"]["expected"] == "send_back"]
    n = len(viol)
    w, h, left, top = 760, 250, 74, 18
    col = (w - left - 10) / n
    maxm = max(p["memory_size"] for p in viol) or 1
    plot_h = 120
    out = [f'<svg class="tl" viewBox="0 0 {w} {h}" role="img" aria-label="Decisions in memory and reasons found, case by case, in date order">']
    for t in (0, 10, 20, 30):
        if t > maxm + 2:
            continue
        y = top + plot_h - plot_h * t / maxm
        out.append(f'<line x1="{left}" x2="{w-10}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{left-6}" y="{y+4:.1f}" class="ax" text-anchor="end">{t}</text>')
    prev_date = None
    for i, p in enumerate(viol):
        x = left + i * col
        m = p["memory_size"]
        bh = plot_h * m / maxm
        out.append(f'<rect x="{x+2:.1f}" y="{top+plot_h-bh:.1f}" width="{col-4:.1f}" height="{bh:.1f}" class="mem"><title>{esc(p["case"]["id"])}: {m} earlier decisions in memory</title></rect>')
        rows = (("No memory", p["grade_without"]["verdict_ok"]), ("First pass", p["grade_with"]["verdict_ok"]), ("Amended", p["amended"]["grade"]["verdict_ok"]))
        for row, (name, ok) in enumerate(rows):
            cls = "pass" if ok else "fail"
            y = top + plot_h + 14 + row * (col + 2)
            out.append(f'<rect x="{x+2:.1f}" y="{y:.1f}" width="{col-4:.1f}" height="{col-4:.1f}" rx="2" class="sq {cls}"><title>{esc(p["case"]["id"])}, {name}: {"flagged" if ok else "approved"}</title></rect>')
        d = p["case"]["date"]
        if d != prev_date:
            out.append(f'<text x="{x+2:.1f}" y="{h-4}" class="ax">{d[:7]}</text>')
            prev_date = d
    y0 = top + plot_h + 14
    for row, name in enumerate(("no memory", "first pass", "amended")):
        out.append(f'<text x="{left-6}" y="{y0+row*(col+2)+col/2+1:.1f}" class="ax" text-anchor="end">{name}</text>')
    out.append(f'<text x="{left}" y="{top-6}" class="ax">earlier decisions in memory</text>')
    out.append("</svg>")
    return "".join(out)


def build() -> str:
    packets = json.loads((ROOT / "results" / "packets.json").read_text(encoding="utf-8"))
    s = json.loads((ROOT / "results" / "summary.json").read_text(encoding="utf-8"))
    wm, wo = s["with_memory"], s["without_memory"]
    nv, nc = s["fdic_claims"], s["controls"]
    am = s["amended"]
    lead_desc = (
        f"First pass flagged {wm['caught']} of {nv} real FDIC-cited claims; after one reviewer override changed the standard, "
        f"{am['caught']} of {nv}, with {am['controls_approved']} of {nc} control lines still approved."
    )
    data = json.dumps({"packets": packets, "cats": CAT_NAMES}, ensure_ascii=False).replace("</", "<\\/")
    tmpl = (ROOT / "scripts" / "page.html").read_text(encoding="utf-8")
    page = (
        tmpl.replace("{{DESC}}", esc(lead_desc))
        .replace("{{NV}}", str(nv))
        .replace("{{NC}}", str(nc))
        .replace("{{LETTERS}}", str(s["letters"]))
        .replace("{{WM_ALL}}", str(wm["all_reasons"]))
        .replace("{{WO_ALL}}", str(wo["all_reasons"]))
        .replace("{{WM_CAUGHT}}", str(wm["caught"]))
        .replace("{{WO_CAUGHT}}", str(wo["caught"]))
        .replace("{{WM_CTL}}", str(wm["controls_approved"]))
        .replace("{{WO_CTL}}", str(wo["controls_approved"]))
        .replace("{{MEM_AVAIL}}", str(s["memory_available"]))
        .replace("{{MA_WITH}}", str(s["memory_available_all_reasons_with"]))
        .replace("{{MA_WITHOUT}}", str(s["memory_available_all_reasons_without"]))
        .replace("{{CITED}}", str(s["cited_precedent"]))
        .replace("{{RW_N}}", str(s["rewrites_reviewed"]))
        .replace("{{RW_HELD}}", str(s["rewrites_reviewed"] - s["rewrites_cleared"]))
        .replace("{{RW_OK}}", str(s["rewrites_cleared"]))
        .replace("{{AM_CAUGHT}}", str(am["caught"]))
        .replace("{{AM_CTL}}", str(am["controls_approved"]))
        .replace("{{PRB_OK}}", str(s["probe"]["ok"]))
        .replace("{{PRB_N}}", str(s["probe"]["cases"]))
        .replace("{{COST}}", f"{s['cost_usd']['total']:.2f}")
        .replace("{{TIMELINE}}", timeline_svg(packets))
        .replace("{{DATA}}", data)
        .replace("{{REPO}}", REPO)
    )
    return page


if __name__ == "__main__":
    out = ROOT / "docs" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(build(), encoding="utf-8")
    print(f"wrote {out}")
