"""What a model can reach through the built-in tools, and who gets an API key."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.tools.builtins import calculator, shell_command
from tests.integration.openai_server import OpenAIServer


@pytest.mark.parametrize("expression", [
    "().__class__", "(1).real", "math.__loader__", "math.sqrt.__self__", "abs.__self__",
    "[].append(1)", "math.sqrt(4).__class__",
])
def test_calculator_gives_no_attributes(expression: str) -> None:
    assert "is not allowed" in calculator(expression)


def test_calculator_still_calculates() -> None:
    assert calculator("math.sqrt(16) + sqrt(9) + max(1, 2)") == "9.0"
    assert calculator("math.pi") == "3.141592653589793"


@pytest.mark.parametrize("command", [
    "find victim.txt -exec touch made.txt ;", "find victim.txt -execdir touch made.txt ;",
    "find victim.txt -delete", "find . -fprint made.txt", "find . -fprintf made.txt x",
    "/usr/bin/find victim.txt -delete",
    "sort -o made.txt victim.txt", "sort -ro made.txt victim.txt",
    "sort victim.txt --out=made.txt",
    "sort --compress-program=touch victim.txt", "uniq victim.txt made.txt",
    "uniq -c victim.txt made.txt",
    "file -C -m victim.txt",
])
def test_shell_readers_cannot_write_or_start_programs(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BINEX_SHELL_ALLOW", raising=False)
    Path("victim.txt").write_text("b\na\n")
    assert "is not permitted" in shell_command(command)
    assert [p.name for p in tmp_path.iterdir()] == ["victim.txt"]


def test_shell_readers_still_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("notes.txt").write_text("b\na\n")
    assert shell_command("sort -r notes.txt") == "b\na\n"
    assert shell_command("uniq -c notes.txt").split() == ["1", "b", "1", "a"]
    assert "notes.txt" in shell_command("find . -name '*.txt' -type f")
    monkeypatch.setenv("BINEX_SHELL_ALLOW", "find")
    shell_command("find notes.txt -delete")
    assert not Path("notes.txt").exists()


@pytest.mark.parametrize("fallback, expected_key, at_fallback", [
    ("nvidia_nim/other", "NVIDIA-KEY", True),
    ("openai/other", "OPENAI-KEY", False),  # same provider: same account and address
])
def test_a_key_goes_only_to_its_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    fallback: str, expected_key: str, at_fallback: bool,
) -> None:
    primary, other = OpenAIServer(), OpenAIServer()
    primary.reply = lambda n, body: 503 if body["model"] == "first" else ("done", "stop")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "NVIDIA-KEY")
    monkeypatch.setenv("NVIDIA_NIM_API_BASE", other.url)
    Path("flow.yaml").write_text(f"""\
version: 1
name: flow
nodes:
  a:
    agent: llm://openai/first
    system_prompt: hi
    outputs: [out]
    config: {{api_key: OPENAI-KEY, api_base: "{primary.url}"}}
    fallbacks: [{fallback}]
""")
    try:
        result = CliRunner().invoke(cli, ["run", "flow.yaml"])
    finally:
        primary.close()
        other.close()
    assert result.exit_code == 0, result.output
    assert set(primary.keys) == {"OPENAI-KEY"}
    assert (other.keys if at_fallback else primary.keys[-1:]) == [expected_key]
    assert primary.bodies[-1]["model"] == ("first" if at_fallback else "other")
