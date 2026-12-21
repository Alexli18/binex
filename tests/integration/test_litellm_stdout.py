"""litellm must never write to Binex's stdout.

For a model missing from its price map (or an unknown provider), litellm prints
"Provider List: ..." to stdout unless ``litellm.suppress_debug_info`` is set.
Found in a live run against OpenRouter free models: it broke `binex run --json`
and `eval run --json`, and would corrupt `binex mcp serve`, whose stdout is the
JSON-RPC channel.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli

SRC = Path(__file__).parents[2] / "src" / "binex"
UNPRICED = "openrouter/no-such-vendor/free-model:free"
_real = litellm.acompletion


def _runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:  # click >= 8.2 separates stdout/stderr already
        return CliRunner()


def test_binex_run_json_stays_clean_with_an_unpriced_llm_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setattr(sys.modules["litellm"], "suppress_debug_info", False)
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: unpriced\n"
        "nodes:\n"
        "  writer:\n"
        f'    agent: "llm://{UNPRICED}"\n'
        '    system_prompt: "Say hi."\n'
        "    outputs: [result]\n"
    )

    async def fake(**kwargs):
        return await _real(**kwargs, mock_response="hi there")

    with patch("litellm.acompletion", fake):
        result = _runner().invoke(cli, ["run", str(wf), "--json"])

    assert result.exit_code == 0, result.output
    assert "Provider List" not in result.stdout
    assert json.loads(result.stdout)["status"] == "completed"


def test_every_litellm_import_site_silences_it() -> None:
    """A new `import litellm` without quiet_litellm() would bring the bug back."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "llm_runtime.py":
            continue
        text = path.read_text()
        if re.search(r"^\s*(import litellm\b|from litellm\b)", text, re.M) \
                and "quiet_litellm()" not in text:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == [], f"import litellm without quiet_litellm(): {offenders}"
