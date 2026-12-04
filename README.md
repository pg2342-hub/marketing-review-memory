# marketing-review-memory

A review desk for fintech marketing copy that talks about FDIC deposit insurance. For each ad, app screen, social post or review page, it prepares a packet for a human reviewer: a recommendation, every problem tied to a section of the rule, the past decisions it relied on, a compliant rewrite, and the one question the reviewer should answer. Past decisions are kept with their reasoning, so a new piece of copy starts from the closest earlier call instead of from scratch.

Demo: https://pranavgudise.dev/marketing-review-memory/

## Data

- 31 real statements the FDIC quoted as false or misleading in nine public letters under Section 18(a)(4) of the FDI Act (August 2022 to September 2025), each with its source URL. The FDIC's stated reasons stand in for a reviewer's past decisions. The reason categories (R1 to R6) are this build's coding of those stated reasons.
- 4 synthetic controls written for this build to follow the rule, about fictional companies. They should be approved.
- The rule summary in `data/rule.md` is a plain-language summary of 12 CFR 328.102 written for this build, not the regulation's text and not legal advice.

On the first pass, the memory for each case holds only letters dated before it, so the model never sees the decision on the case it is reviewing. The later runs differ: the partner-file session shows the same company's earlier lines from the same letter, the override and amended runs show OVR-1 (written from the 2025 letter) to every case, and the amended standard was written from the two first-pass misses, so its 31 of 31 is in-sample. Three probes in `data/probes.jsonl`, written after the amendment, test it both ways. The rewrite review retrieves from all letters, which works against clearing a rewrite, not for it. Retrieval is plain TF-IDF in code; no model call picks precedents.

## Run it

```
python -m unittest discover -s tests -t .   # no API calls
python review.py --dry-run                  # print one prompt
python review.py --phase main               # Message Batches: every case with and without memory
python review.py --phase rewrites           # re-review each suggested rewrite
python review.py --phase session            # partner-file review, same company first
python review.py --phase override           # one saved reviewer override
python review.py --phase amended            # every case under the amended standard
python review.py --phase probe              # three new lines testing the amended standard
python review.py --grade                    # results/summary.json, results/packets.json
python scripts/build_demo.py                # docs/index.html
```

The API runs use `claude-opus-5-5` through the Message Batches API and need `ANTHROPIC_API_KEY`. In this repo they run in the `record` GitHub Actions workflow.
