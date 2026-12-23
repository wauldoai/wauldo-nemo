"""Run the Wauldo rails inside NeMo Guardrails against the live API.

    pip install 'wauldo-nemo[nemo]'
    export WAULDO_API_KEY=wld_live_...
    python examples/run_example.py

`verify_only()` runs the rail on fixed answers through NeMo's runtime and needs
no generation LLM. With OPENAI_API_KEY set, `full_pipeline()` also runs a real
generate-then-verify turn.
"""

import asyncio
import os
from pathlib import Path

from nemoguardrails import LLMRails, RailsConfig

# The rails are registered by config.py, which NeMo loads with the folder.
CONFIG = str(Path(__file__).parent / "config")
CONTEXT = "Rust was first released in 2010 by Mozilla Research. The capital of France is Paris."


async def verify_only(rails: LLMRails) -> None:
    cases = [
        ("Rust was first released in 1999 by Google.", "hallucinated"),
        ("Rust was first released in 2010 by Mozilla Research.", "grounded"),
    ]
    for answer, label in cases:
        result, _ = await rails.runtime.action_dispatcher.execute_action(
            "wauldo_fact_check", {"bot_message": answer, "source_context": CONTEXT}
        )
        verdict = result.return_value
        print(
            f"[{label}] decision={verdict['decision']} verdict={verdict['verdict']} "
            f"halluc={verdict['hallucination_rate']:.2f} note={verdict['note']}"
        )
        for claim in verdict["claims"]:
            if not claim["supported"]:
                print(f"    ✗ {claim['text']!r}")
                print(f"      evidence={claim['evidence']!r} reason={claim['reason']}")


async def full_pipeline(rails: LLMRails) -> None:
    response = await rails.generate_async(
        messages=[
            {"role": "context", "content": {"relevant_chunks": CONTEXT}},
            {"role": "user", "content": "When was Rust first released?"},
        ]
    )
    print("[full pipeline]", response["content"])


async def main() -> None:
    has_llm = "OPENAI_API_KEY" in os.environ
    # NeMo's OpenAI client wants a key even when it is never called.
    os.environ.setdefault("OPENAI_API_KEY", "not-used")
    rails = LLMRails(RailsConfig.from_path(CONFIG))
    await verify_only(rails)
    if has_llm:
        await full_pipeline(rails)
    else:
        print("(set OPENAI_API_KEY to also run a full generate-then-verify turn)")


if __name__ == "__main__":
    asyncio.run(main())
