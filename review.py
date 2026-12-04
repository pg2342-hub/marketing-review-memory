"""Review fintech marketing copy for FDIC deposit-insurance claims, reusing past reviewer decisions.

Each case is one real claim the FDIC quoted in a public Section 18(a)(4) letter (plus four synthetic
controls that follow the rule). The reviewer's memory at any case holds only decisions from letters
dated before it, so the model never sees the answer to the case it is reviewing.

    python review.py --dry-run            # print one prompt, no API calls
    python review.py --phase main         # memory and no-memory reviews, one batch
    python review.py --phase rewrites     # re-review the suggested rewrites, one batch
    python review.py --grade              # write results/summary.json and results/packets.json

Batches are resumable: a finished batch's raw results are kept in results/ and never re-run.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
RESULTS = ROOT / "results"
MODEL = "claude-opus-5-5"
CATEGORIES = ["R1", "R2", "R3", "R4", "R5", "R6"]
TOP_K = 3

# Batch prices for this model, dollars per million tokens (half of standard).
PRICE = {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50}

SCHEMA = {
    "type": "object",
    "properties": {
        "recommendation": {"type": "string", "enum": ["approve", "send_back", "escalate"]},
        "categories": {"type": "array", "items": {"type": "string", "enum": CATEGORIES}},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": CATEGORIES},
                    "excerpt": {"type": "string"},
                    "why": {"type": "string"},
                    "section": {"type": "string"},
                },
                "required": ["category", "excerpt", "why", "section"],
                "additionalProperties": False,
            },
        },
        "precedents_used": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "how_similar": {"type": "string"}},
                "required": ["id", "how_similar"],
                "additionalProperties": False,
            },
        },
        "suggested_rewrite": {"type": "string"},
        "reviewer_question": {"type": "string"},
    },
    "required": ["recommendation", "categories", "issues", "precedents_used", "suggested_rewrite", "reviewer_question"],
    "additionalProperties": False,
}

SYSTEM_INTRO = """You prepare review packets for a compliance reviewer at a bank that partners with fintech companies. \
The reviewer checks the fintech's marketing copy (ads, app screens, social posts, help pages, review sites that \
promote it) for statements about FDIC deposit insurance before it goes live. You never make the final call; the \
reviewer does. Your packet should let the reviewer decide in under a minute.

For each piece of copy:
1. Recommend approve, send_back, or escalate (escalate only when the copy cannot be judged without facts you do not have).
2. List every problem as an issue: its reason category, the exact excerpt, why it misleads a reasonable consumer, and the section of the rule.
3. If past reviewer decisions are provided, say which ones you relied on and how the new copy is similar. Only cite ids from the list you were given. If none apply, return an empty list.
4. For send_back, write a compliant rewrite that keeps the marketing intent. Use a bracketed placeholder such as [Partner Bank, N.A.] for any fact the copy does not give you. For approve, return an empty string.
5. Ask the reviewer the one question that matters most for this decision.

Copy that does not mention deposit insurance, the FDIC, or insured status is outside this review and should be approved. \
Judge what the copy says on its own, in the channel given, as a reasonable consumer would read it.

"""


def load_cases() -> list[dict]:
    return [json.loads(line) for line in (DATA / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]


AMENDED = (
    "Copy that does not mention deposit insurance, the FDIC, or insured status is outside this review and should be approved, "
    "unless the same company's other copy in memory claims FDIC coverage. In that case, read the line as part of the company's "
    "file: a line about where customer funds are held or which banks hold them, that does not name the insured bank or banks, "
    "is a material omission under 328.102(b)(5)(i). (Standard amended after reviewer override OVR-1.)\nJudge what the copy says "
    "in the channel given, as a reasonable consumer would read it."
)


def system_prompt(amended: bool = False) -> list[dict]:
    intro = SYSTEM_INTRO
    if amended:
        old = intro[intro.index("Copy that does not mention"):]
        intro = intro.replace(old, AMENDED + "\n\n")
    text = intro + (DATA / "rule.md").read_text(encoding="utf-8")
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


# ---------- memory and retrieval (code only, no model calls) ----------

TOKEN = re.compile(r"[a-z0-9$%]+")
STOP = set("the a an and or of to in on for is are be by with your you our we it its that this as at from all can".split())


def tokens(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOP]


def memory_for(case: dict, cases: list[dict]) -> list[dict]:
    """Decided cases the reviewer could know about: FDIC letters dated strictly before this case."""
    if case["date"] == "synthetic":
        return [c for c in cases if c["source"] == "fdic_letter"]
    return [c for c in cases if c["source"] == "fdic_letter" and c["date"] < case["date"]]


def retrieve(text: str, memory: list[dict], k: int = TOP_K) -> list[dict]:
    if not memory:
        return []
    docs = [tokens(m["quote"]) for m in memory]
    df = Counter(t for d in docs for t in set(d))
    n = len(docs)

    def vec(toks: list[str]) -> dict[str, float]:
        tf = Counter(toks)
        return {t: c * (math.log((1 + n) / (1 + df.get(t, 0))) + 1) for t, c in tf.items()}

    def cos(a: dict, b: dict) -> float:
        dot = sum(v * b.get(t, 0.0) for t, v in a.items())
        na = math.sqrt(sum(v * v for v in a.values()))
        nb = math.sqrt(sum(v * v for v in b.values()))
        return dot / (na * nb) if na and nb else 0.0

    q = vec(tokens(text))
    scored = sorted(((cos(q, vec(d)), m) for d, m in zip(docs, memory)), key=lambda x: (-x[0], x[1]["seq"]))
    return [dict(m, score=round(s, 3)) for s, m in scored[:k] if s > 0]


def session_precedents(case: dict, cases: list[dict]) -> list[dict]:
    """Partner-file review: earlier decisions on the same company's copy come first, then the closest others."""
    same = [c for c in cases if c["source"] == "fdic_letter" and c["url"] == case["url"] and c["seq"] < case["seq"]]
    same = [dict(c, same_partner=True) for c in same[-5:]]
    others = retrieve(case["quote"], memory_for(case, cases))
    return same + others


def format_precedent(m: dict) -> str:
    who = "same company, decided earlier in this review" if m.get("same_partner") else f"decided {m['date']}"
    return (
        f"[{m['id']}] {who} | channel: {m['channel']}\n"
        f"  copy: \"{m['quote']}\"\n"
        f"  reviewer decision: {m.get('decision', 'send back')} | reasons: {', '.join(m['labels']) or 'none'}\n"
        f"  reviewer note: {m['reason']} | rule cited: {m['cite']}"
    )


def user_message(text: str, channel: str, precedents: list[dict] | None) -> str:
    parts = [f"Copy to review (channel: {channel}):\n<<<\n{text}\n>>>"]
    if precedents is None:
        pass
    elif precedents:
        parts.append("Past reviewer decisions retrieved from memory, most similar first:\n" + "\n".join(format_precedent(p) for p in precedents))
    else:
        parts.append("Past reviewer decisions retrieved from memory: none yet. Memory is empty for this case.")
    return "\n\n".join(parts)


def params(text: str, channel: str, precedents: list[dict] | None, amended: bool = False) -> dict:
    return {
        "model": MODEL,
        "max_tokens": 16000,
        "system": system_prompt(amended),
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        "messages": [{"role": "user", "content": user_message(text, channel, precedents)}],
    }


# ---------- batches ----------

def raw_path(name: str) -> Path:
    return RESULTS / f"raw_{name}.jsonl"


def run_batch(name: str, requests: list[tuple[str, dict]]) -> None:
    out = raw_path(name)
    if out.exists():
        print(f"{name}: results already saved, skipping")
        return
    import anthropic
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    client = anthropic.Anthropic()
    id_file = RESULTS / f"batch_{name}.txt"
    if id_file.exists():
        batch_id = id_file.read_text().strip()
        print(f"{name}: resuming batch {batch_id}")
    else:
        batch = client.messages.batches.create(
            requests=[Request(custom_id=cid, params=MessageCreateParamsNonStreaming(**p)) for cid, p in requests]
        )
        batch_id = batch.id
        id_file.write_text(batch_id + "\n")
        print(f"{name}: created batch {batch_id} with {len(requests)} requests")
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if b.processing_status == "ended":
            break
        print(f"{name}: {b.processing_status}, processing {b.request_counts.processing}")
        time.sleep(30)
    rows = []
    for r in client.messages.batches.results(batch_id):
        row = {"custom_id": r.custom_id, "type": r.result.type}
        if r.result.type == "succeeded":
            msg = r.result.message
            row["stop_reason"] = msg.stop_reason
            row["text"] = next((blk.text for blk in msg.content if blk.type == "text"), "")
            u = msg.usage
            row["usage"] = {
                "input": u.input_tokens,
                "output": u.output_tokens,
                "cache_read": u.cache_read_input_tokens or 0,
                "cache_write": u.cache_creation_input_tokens or 0,
            }
        else:
            row["error"] = str(getattr(r.result, "error", ""))
        rows.append(row)
    rows.sort(key=lambda x: x["custom_id"])
    out.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
    bad = [x["custom_id"] for x in rows if x["type"] != "succeeded"]
    print(f"{name}: saved {len(rows)} results; not succeeded: {bad}")


def load_raw(name: str) -> dict[str, dict]:
    p = raw_path(name)
    if not p.exists():
        return {}
    out = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["type"] == "succeeded" and row.get("stop_reason") == "end_turn":
            try:
                row["packet"] = json.loads(row["text"])
            except json.JSONDecodeError:
                row["packet"] = None
        out[row["custom_id"]] = row
    return out


def main_requests(cases: list[dict]) -> list[tuple[str, dict]]:
    reqs = []
    for c in cases:
        prec = retrieve(c["quote"], memory_for(c, cases))
        reqs.append((f"mem-{c['id']}", params(c["quote"], c["channel"], prec)))
        reqs.append((f"cold-{c['id']}", params(c["quote"], c["channel"], None)))
    return reqs


def load_overrides() -> list[dict]:
    path = DATA / "overrides.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def format_override(o: dict) -> str:
    return (
        f"[{o['id']}] reviewer override on {o['case']}: the agent recommended {o['agent_said']}; the reviewer decided {o['reviewer_call']} "
        f"| reasons: {', '.join(o['labels'])}\n  reviewer note: {o['note']}"
    )


OVERRIDE_CASES = ["RC-5", "CTL-1", "CTL-2", "CTL-3", "CTL-4"]


def override_requests(cases: list[dict]) -> list[tuple[str, dict]]:
    """Re-review after the reviewer's override is saved: the override plus the usual memory."""
    by_id = {c["id"]: c for c in cases}
    ovr = load_overrides()
    reqs = []
    for cid in OVERRIDE_CASES:
        c = by_id[cid]
        prec = session_precedents(c, cases) if c["source"] == "fdic_letter" else retrieve(c["quote"], memory_for(c, cases))
        msg = user_message(c["quote"], c["channel"], prec)
        msg += "\n\nReviewer overrides saved in memory (these change the standard for later cases):\n" + "\n".join(format_override(o) for o in ovr)
        p = params(c["quote"], c["channel"], prec)
        p["messages"] = [{"role": "user", "content": msg}]
        reqs.append((f"ovr-{cid}", p))
    return reqs


def amended_requests(cases: list[dict]) -> list[tuple[str, dict]]:
    """Every case again under the amended standard, with the partner file and the override in memory."""
    ovr = load_overrides()
    reqs = []
    for c in cases:
        prec = session_precedents(c, cases) if c["source"] == "fdic_letter" else retrieve(c["quote"], memory_for(c, cases))
        p = params(c["quote"], c["channel"], prec, amended=True)
        mine = [o for o in ovr if o["case"] != c["id"]]  # never show a case its own override
        if mine:
            p["messages"][0]["content"] += "\n\nReviewer overrides saved in memory:\n" + "\n".join(format_override(o) for o in mine)
        reqs.append((f"amd-{c['id']}", p))
    return reqs


def load_probes() -> list[dict]:
    return [json.loads(l) for l in (DATA / "probes.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def probe_requests() -> list[tuple[str, dict]]:
    """New lines written after the amendment, each with its own fictional company file, to test both sides of the amended rule."""
    reqs = []
    for pr in load_probes():
        file_ = [dict(f, same_partner=True) for f in pr["file"]]
        reqs.append((f"prb-{pr['id']}", params(pr["quote"], pr["channel"], file_, amended=True)))
    return reqs


def session_requests(cases: list[dict]) -> list[tuple[str, dict]]:
    reqs = []
    for c in cases:
        prec = session_precedents(c, cases)
        if c["source"] == "fdic_letter" and any(p.get("same_partner") for p in prec):
            reqs.append((f"ses-{c['id']}", params(c["quote"], c["channel"], prec)))
    return reqs


def rewrite_requests(cases: list[dict]) -> list[tuple[str, dict]]:
    mem = load_raw("main")
    allmem = [c for c in cases if c["source"] == "fdic_letter"]
    reqs = []
    for c in cases:
        row = mem.get(f"mem-{c['id']}")
        pk = row and row.get("packet")
        if pk and pk["recommendation"] == "send_back" and pk["suggested_rewrite"].strip():
            text = pk["suggested_rewrite"]
            prec = retrieve(text, allmem)
            reqs.append((f"rw-{c['id']}", params(text, c["channel"], prec)))
    return reqs


# ---------- grading (code only) ----------

def flagged(rec: str) -> bool:
    return rec in ("send_back", "escalate")


def grade_packet(case: dict, pk: dict | None) -> dict:
    if pk is None:
        return {"ok": False, "verdict_ok": False, "recall": 0.0, "all_reasons": False, "extra": []}
    if case["expected"] == "approve":
        verdict_ok = pk["recommendation"] == "approve"
        return {"ok": verdict_ok, "verdict_ok": verdict_ok, "recall": None, "all_reasons": None, "extra": pk["categories"]}
    verdict_ok = flagged(pk["recommendation"])
    labels = set(case["labels"])
    got = set(pk["categories"]) | {i["category"] for i in pk["issues"]}
    recall = len(labels & got) / len(labels)
    return {
        "ok": verdict_ok and labels <= got,
        "verdict_ok": verdict_ok,
        "recall": round(recall, 3),
        "all_reasons": labels <= got,
        "extra": sorted(got - labels),
    }


def cost(rows: dict[str, dict]) -> float:
    total = 0.0
    for r in rows.values():
        u = r.get("usage")
        if u:
            total += sum(u[k] * PRICE[k] for k in PRICE) / 1e6
    return round(total, 4)


def grade(cases: list[dict]) -> dict:
    main = load_raw("main")
    rw = load_raw("rewrites")
    ses = load_raw("session")
    ovr = load_raw("override")
    amd = load_raw("amended")
    prb = load_raw("probe")
    packets, summary_rows = [], []
    for c in cases:
        mem_prec = retrieve(c["quote"], memory_for(c, cases))
        m = main.get(f"mem-{c['id']}", {})
        k = main.get(f"cold-{c['id']}", {})
        r = rw.get(f"rw-{c['id']}", {})
        gm = grade_packet(c, m.get("packet"))
        gk = grade_packet(c, k.get("packet"))
        cited = [p["id"] for p in (m.get("packet") or {}).get("precedents_used", [])]
        valid_cited = [i for i in cited if i in {p["id"] for p in mem_prec}]
        rw_pk = r.get("packet")
        sp = ses.get(f"ses-{c['id']}", {}).get("packet")
        op = ovr.get(f"ovr-{c['id']}", {}).get("packet")
        ap_ = amd.get(f"amd-{c['id']}", {}).get("packet")
        packets.append({
            "case": c,
            "memory_size": len(memory_for(c, cases)),
            "retrieved": [{"id": p["id"], "score": p["score"], "quote": p["quote"], "labels": p["labels"], "date": p["date"]} for p in mem_prec],
            "with_memory": m.get("packet"),
            "without_memory": k.get("packet"),
            "grade_with": gm,
            "grade_without": gk,
            "cited_valid": valid_cited,
            "cited_invalid": [i for i in cited if i not in valid_cited],
            "rewrite_review": rw_pk,
            "amended": ap_ and {"packet": ap_, "grade": grade_packet(c, ap_)},
            "after_override": op and {"packet": op, "grade": grade_packet(c, op)},
            "session": sp and {"packet": sp, "grade": grade_packet(c, sp),
                               "same_partner": [p["id"] for p in session_precedents(c, cases) if p.get("same_partner")]},
        })
        summary_rows.append((c, gm, gk, valid_cited, rw_pk))

    viol = [(c, gm, gk, v, rw) for c, gm, gk, v, rw in summary_rows if c["expected"] == "send_back"]
    ctl = [(c, gm, gk, v, rw) for c, gm, gk, v, rw in summary_rows if c["expected"] == "approve"]
    with_mem_avail = [x for x in viol if memory_for(x[0], cases)]

    def count(rows, idx, key):
        return sum(1 for x in rows if x[idx][key])

    summary = {
        "model": MODEL,
        "cases": len(cases),
        "fdic_claims": len(viol),
        "controls": len(ctl),
        "letters": len({c["url"] for c, *_ in viol}),
        "with_memory": {
            "caught": count(viol, 1, "verdict_ok"),
            "all_reasons": count(viol, 1, "all_reasons"),
            "controls_approved": count(ctl, 1, "verdict_ok"),
        },
        "without_memory": {
            "caught": count(viol, 2, "verdict_ok"),
            "all_reasons": count(viol, 2, "all_reasons"),
            "controls_approved": count(ctl, 2, "verdict_ok"),
        },
        "memory_available": len(with_mem_avail),
        "memory_available_all_reasons_with": count(with_mem_avail, 1, "all_reasons"),
        "memory_available_all_reasons_without": count(with_mem_avail, 2, "all_reasons"),
        "cited_precedent": sum(1 for x in with_mem_avail if x[3]),
        "rewrites_reviewed": sum(1 for x in viol if x[4]),
        "rewrites_cleared": sum(1 for x in viol if x[4] and x[4]["recommendation"] == "approve"),
        "cost_usd": {"main": cost(main), "rewrites": cost(rw), "session": cost(ses), "override": cost(ovr), "amended": cost(amd), "probe": cost(prb)},
    }
    sess = [p for p in packets if p["session"]]
    summary["session"] = {
        "cases": len(sess),
        "caught_letter_memory": sum(1 for p in sess if p["grade_with"]["verdict_ok"]),
        "caught_partner_file": sum(1 for p in sess if p["session"]["grade"]["verdict_ok"]),
        "newly_caught": [p["case"]["id"] for p in sess if p["session"]["grade"]["verdict_ok"] and not p["grade_with"]["verdict_ok"]],
        "lost": [p["case"]["id"] for p in sess if p["grade_with"]["verdict_ok"] and not p["session"]["grade"]["verdict_ok"]],
    }
    summary["override"] = {p["case"]["id"]: p["after_override"]["packet"]["recommendation"] for p in packets if p["after_override"]}
    am = [p for p in packets if p["amended"]]
    summary["amended"] = {
        "caught": sum(1 for p in am if p["case"]["expected"] == "send_back" and p["amended"]["grade"]["verdict_ok"]),
        "controls_approved": sum(1 for p in am if p["case"]["expected"] == "approve" and p["amended"]["grade"]["verdict_ok"]),
        "all_reasons": sum(1 for p in am if p["case"]["expected"] == "send_back" and p["amended"]["grade"]["all_reasons"]),
        "newly_caught": [p["case"]["id"] for p in am if p["amended"]["grade"]["verdict_ok"] and not p["grade_with"]["verdict_ok"]],
        "lost": [p["case"]["id"] for p in am if p["grade_with"]["verdict_ok"] and not p["amended"]["grade"]["verdict_ok"]],
    }
    probes = []
    for pr in load_probes():
        pk = prb.get(f"prb-{pr['id']}", {}).get("packet")
        probes.append({"probe": pr, "packet": pk, "grade": grade_packet(pr, pk)})
    summary["probe"] = {
        "cases": len(probes),
        "ok": sum(1 for x in probes if x["grade"]["verdict_ok"]),
        "results": {x["probe"]["id"]: (x["packet"] or {}).get("recommendation") for x in probes},
    }
    (RESULTS / "probes.json").write_text(json.dumps(probes, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    summary["cost_usd"]["total"] = round(sum(summary["cost_usd"].values()), 4)
    (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (RESULTS / "packets.json").write_text(json.dumps(packets, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["main", "rewrites", "session", "override", "amended", "probe"])
    ap.add_argument("--grade", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    RESULTS.mkdir(exist_ok=True)
    cases = load_cases()
    if a.dry_run:
        reqs = main_requests(cases)
        cid, p = next(x for x in reqs if x[0] == "mem-PP-1")
        print(p["system"][0]["text"][:400], "...\n")
        print(p["messages"][0]["content"])
        print(f"\n{len(reqs)} main requests")
        return 0
    if a.phase == "main":
        run_batch("main", main_requests(cases))
    if a.phase == "rewrites":
        run_batch("rewrites", rewrite_requests(cases))
    if a.phase == "amended":
        run_batch("amended", amended_requests(cases))
    if a.phase == "override":
        run_batch("override", override_requests(cases))
    if a.phase == "session":
        run_batch("session", session_requests(cases))
    if a.phase == "probe":
        run_batch("probe", probe_requests())
    if a.grade:
        print(json.dumps(grade(cases), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
