"""The README's own files and code must keep working."""

import ast
import asyncio
import inspect
import json
import re
import runpy
from pathlib import Path

import pytest

import wauldo_nemo

ROOT = Path(__file__).parent.parent
BLOCKS = re.findall(r"^```(\w+)\n(.*?)^```", (ROOT / "README.md").read_text("utf-8"), re.M | re.S)


def block(language, containing):
    return next(code for lang, code in BLOCKS if lang == language and containing in code)


def test_version_is_the_same_everywhere():
    version = wauldo_nemo.__version__
    assert f'\nversion = "{version}"\n' in (ROOT / "pyproject.toml").read_text("utf-8")
    assert f"## [{version}]" in (ROOT / "CHANGELOG.md").read_text("utf-8")


def test_first_snippet(services, tmp_path, capsys):
    script = tmp_path / "first.py"
    script.write_text(block("python", "wauldo_fact_check_action"), "utf-8")
    runpy.run_path(str(script))
    assert services.checks[0]["source_context"] == "Our return policy: 14 days."
    assert capsys.readouterr().out.startswith("allow")  # the fake only blocks "1999"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Rust came out in 1999.", "I can't confirm that from the provided sources"),
        ("It maybe did.", "It maybe did.\n\n(Note: parts of this answer"),
    ],
)
def test_bot_from_the_readme(services, tmp_path, monkeypatch, capsys, answer, expected):
    pytest.importorskip("nemoguardrails")
    services.answer = answer
    (tmp_path / "config").mkdir()
    base_url = f"model: gpt-4o-mini\n    parameters:\n      base_url: {services.url}/v1"
    yml = block("yaml", "models:").replace("model: gpt-4o-mini", base_url)
    (tmp_path / "config" / "config.yml").write_text(yml)
    (tmp_path / "config" / "config.py").write_text(block("python", "def init(app)"))
    (tmp_path / "config" / "rails.co").write_text(block("colang", "define flow"))
    script = tmp_path / "bot.py"
    script.write_text(block("python", "use_iorails=False"))
    monkeypatch.chdir(tmp_path)
    runpy.run_path(str(script))
    assert capsys.readouterr().out.startswith(expected)


def test_notebook(services, capsys):
    pytest.importorskip("nemoguardrails")
    notebook = json.loads((ROOT / "examples" / "quickstart.ipynb").read_text("utf-8"))
    cells = ["".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code"]

    async def execute():
        scope = {}
        for source in cells:
            if source.startswith("%pip"):
                continue
            # Top-level await, as in Jupyter.
            code = compile(source, "quickstart.ipynb", "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            result = eval(code, scope)
            if inspect.isawaitable(result):
                await result
        await scope["ask"]("When?", "Rust came out in 1999.")
        await scope["ask"]("When?", "It maybe did.")

    asyncio.run(execute())
    out = capsys.readouterr().out
    assert "user reads: I can't confirm that" in out
    assert "user reads: It maybe did.\n\n(Note: parts of this answer" in out
