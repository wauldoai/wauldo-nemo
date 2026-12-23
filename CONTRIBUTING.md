# Contributing

```bash
git clone https://github.com/wauldoai/wauldo-nemo && cd wauldo-nemo
pip install -e '.[dev,nemo]' ruff==0.14.2
pytest
ruff check && ruff format --check && mypy --strict src/wauldo_nemo
```

The tests need no API key: `tests/fake_services.py` stands in for Wauldo and for
the main LLM. `tests/test_runtime.py` runs the shipped examples through the real
NeMo Guardrails runtime and is skipped when it is not installed.

- Add a test that fails without your change. For anything the user would notice,
  put it in `test_runtime.py`.
- `policy.py` may only escalate the server's decision, never soften it.
- Verdict parsing belongs in the `wauldo` SDK, not here.
- Describe user-visible changes in `CHANGELOG.md`.
