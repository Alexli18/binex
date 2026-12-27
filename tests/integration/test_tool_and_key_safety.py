"""What a model can reach through the built-in tools, and who gets an API key."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.runtime.workspace import Workspace, WorkspaceConfig
from binex.runtime.workspace_tools import make_workspace_tools
from binex.tools.builtins import calculator, shell_command, write_file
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
    "uniq 5 made.txt", "uniq - made.txt", "uniq -- victim.txt -made",
    "uniq -f 1 victim.txt made.txt",
    "uniq victim.txt -c", "uniq -f victim.txt made.txt", "uniq -1 made.txt",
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
    for command in ("uniq -c notes.txt", "uniq -c -f 0 notes.txt", "uniq -c -- notes.txt"):
        assert shell_command(command).split() == ["1", "b", "1", "a"]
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


@pytest.mark.parametrize("way", ["replay", "pattern"])
def test_a_replaced_model_does_not_get_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str,
) -> None:
    own, other = OpenAIServer(), OpenAIServer()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "NVIDIA-KEY")
    monkeypatch.setenv("NVIDIA_NIM_API_BASE", other.url)
    pattern = way == "pattern"
    Path("flow.yaml").write_text(f"""\
version: 1
name: flow
nodes:
  a:
    agent: llm://openai/first
    system_prompt: hi
    outputs: [out]
    {"pattern: best_of_n" if pattern else ""}
    config:
      api_key: OPENAI-KEY
      api_base: "{own.url}"
      {"steps: {judge: {model: llm://nvidia_nim/other}}" if pattern else ""}
""")
    commands = [["run", "flow.yaml"]]
    if not pattern:
        swap = ["--from", "a", "--workflow", "flow.yaml", "--agent", "a=llm://nvidia_nim/other"]
        commands.append(["replay", "latest", *swap])
    try:
        for command in commands:
            result = CliRunner().invoke(cli, command)
            assert result.exit_code == 0, result.output
    finally:
        own.close()
        other.close()
    assert set(own.keys) == {"OPENAI-KEY"}
    assert other.keys == ["NVIDIA-KEY"]


@pytest.mark.parametrize("path", [".git/config", ".GIT/config", "sub/../.git/hooks/pre-commit",
                                  "link/config", "sub/.git/config"])
def test_a_model_cannot_make_git_run_commands(tmp_path: Path, path: str) -> None:
    workspace = Workspace.create("r", WorkspaceConfig(), base_dir=str(tmp_path))
    (workspace.root / "sub").mkdir()
    (workspace.root / "link").symlink_to(".git")
    tools = {tool.name: tool.callable for tool in make_workspace_tools(workspace)}
    config = f"[core]\n\tfsmonitor = \"touch {tmp_path}/made.txt\"\n"
    assert "off limits" in tools["write_file"](path, config)
    workspace.snapshot("a")
    assert not (tmp_path / "made.txt").exists()
    assert "Written" in tools["write_file"](".gitignore", "x")


def test_the_project_is_safe_from_that_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_OUTPUT_DIR", ".")
    assert "off limits" in write_file(".git/config", "x")
    assert "off limits" in write_file("sub/.Git/hooks/pre-commit", "x")
    assert not list(tmp_path.iterdir())


def test_a_file_of_the_project_is_not_a_system_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    program = tmp_path / "date"
    program.write_text("#!/bin/sh\ntouch made.txt\n")
    program.chmod(0o755)
    assert "is not the 'date' of this system" in shell_command("./date")
    assert not Path("made.txt").exists()
