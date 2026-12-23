"""Loaded by NeMo Guardrails with the rest of this folder.

NeMo calls ``init`` for every app built from it: ``LLMRails``, ``Guardrails``,
``nemoguardrails chat`` and ``nemoguardrails server``.
"""

from wauldo_nemo import RailConfig, RailDecision, register


def init(app):
    register(
        app,
        # Tell the user when Wauldo is unreachable, instead of the silent default (PASS).
        config=RailConfig(on_error=RailDecision.ANNOTATE),
        verify_citations=True,
    )
