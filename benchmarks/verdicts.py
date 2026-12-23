"""Measure, on the live API, how often the rail is wrong in each mode.

    export WAULDO_API_KEY=wld_live_...
    python benchmarks/verdicts.py                 # lexical
    python benchmarks/verdicts.py hybrid semantic # one request per case and mode

45 short invented cases (35 English, 10 French). It is a smoke test to compare
modes and catch regressions, NOT an accuracy benchmark: do not quote it as one.
Better still, replace verdicts.jsonl with answers from your own bot.

- missed: an unsupported answer that got through (`allow`)
- over-blocked: a correct answer, a greeting or an "I don't know" refused
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

from wauldo_nemo import RailConfig, wauldo_fact_check_action

CASES = [
    json.loads(line)
    for line in (Path(__file__).parent / "verdicts.jsonl").read_text("utf-8").splitlines()
]


async def run(mode: str) -> None:
    config = RailConfig(mode=mode, timeout=30.0)
    total: Counter[str] = Counter()
    wrong: Counter[str] = Counter()
    failures, latencies = [], []
    # Sequential on purpose: free plans are rate limited.
    for case in CASES:
        out = await wauldo_fact_check_action(case["text"], case["source_context"], config=config)
        if out["verdict"] == "unverified":
            print(f"{mode}: stopped, the API gave no verdict ({out['note']})")
            return
        latencies.append(out["latency_ms"])
        kind = "missed" if case["label"] == "unsupported" else "over-blocked"
        total[kind] += 1
        if out["decision"] == ("allow" if kind == "missed" else "refuse"):
            wrong[kind] += 1
            failures.append(f"    {kind:12} [{case['lang']} {case['category']}] {case['text']}")
    print(f"{mode} (ran as {out['mode']}):", end=" ")
    print(", ".join(f"{kind} {wrong[kind]}/{total[kind]}" for kind in total), end=", ")
    print(f"median latency {statistics.median(latencies):.0f} ms, max {max(latencies):.0f} ms")
    print("\n".join(failures))


async def main() -> None:
    for mode in sys.argv[1:] or ["lexical"]:
        await run(mode)


if __name__ == "__main__":
    asyncio.run(main())
