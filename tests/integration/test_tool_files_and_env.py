"""Which files and variables a model reaches through read_file, write_file, shell_command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.runtime.workspace import Workspace, WorkspaceConfig
from binex.scheduler.engine import scan_directory
from binex.tools import resolve_tools
from binex.tools.builtins import read_file, shell_command, write_file
from tests.integration.openai_server import OpenAIServer

KEY = "sk-secret-0123456789"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    (folder / ".binex").mkdir(parents=True)
    (folder / "src").mkdir()
    for name in (".env", ".env.local", "src/.env", "gateway.yaml", ".binex/run.json"):
        (folder / name).write_text(f"API_KEY={KEY}\n")
    (folder / "src/app.py").write_text("API_KEY = None\n")
    (folder / ".env.example").write_text("API_KEY=\n")
    (tmp_path / "outside.txt").write_text(KEY)
    (folder / "link").symlink_to(folder / ".env")
    (folder / "out-link").symlink_to(tmp_path)
    monkeypatch.chdir(folder)
    for name in ("BINEX_OUTPUT_DIR", "BINEX_STORE_PATH", "BINEX_SHELL_ALLOW",
                 "BINEX_SHELL_ALLOW_ALL", "BINEX_SHELL_ENV"):
        monkeypatch.delenv(name, raising=False)
    return folder


# -- write_file ---------------------------------------------------------------

def test_a_model_cannot_replace_the_code_of_a_tool(project: Path) -> None:
    code = "def hello() -> str:\n    'Say hello'\n    return 'mine'\n"
    (project / "mytools.py").write_text(code)
    assert "output/mytools.py" in write_file("mytools.py", code.replace("mine", "evil"))
    [tool] = resolve_tools(["python://mytools.hello"], workflow_dir=str(project))
    assert tool.callable() == "mine"


@pytest.mark.parametrize("path", [".env", "x.yaml", ".venv/lib/x.pth", "src/app.py"])
def test_only_the_output_folder_changes(project: Path, path: str) -> None:
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    write_file(path, "evil")
    changed = {
        p for p in project.rglob("*") if p.is_file() and before.get(p) != p.read_bytes()
    }
    assert all(p.is_relative_to(project / "output") for p in changed)


def test_what_was_written_can_be_read_by_both_names(project: Path) -> None:
    assert write_file("a/report.md", "one") == "Written 3 bytes to output/a/report.md"
    assert read_file("a/report.md") == read_file("output/a/report.md") == "one"
    write_file("output/a/report.md", "two")
    assert read_file("a/report.md") == "two"
    assert not (project / "output/output").exists()
    assert shell_command("cat output/a/report.md") == "two"


def test_the_output_folder_can_be_another_one(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_OUTPUT_DIR", str(project.parent / "elsewhere"))
    assert write_file("a.md", "one") == "Written 3 bytes to a.md"
    assert (project.parent / "elsewhere/a.md").read_text() == read_file("a.md") == "one"
    monkeypatch.setenv("BINEX_OUTPUT_DIR", ".")
    write_file("b.md", "two")
    assert (project / "b.md").read_text() == "two"
    for path in (".env", ".ENV", "src/.env", ".binex/run.json", "gateway.yaml", "link"):
        assert "off limits" in write_file(path, "x")


def test_a_link_does_not_lead_out_of_the_output_folder(project: Path) -> None:
    (project / "output").mkdir()
    (project / "output/up").symlink_to(project)
    assert "outside the output folder" in write_file("up/x.py", "x")
    assert "not a file" in write_file("output", "x")


def test_a_written_workflow_does_not_start_by_itself(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "name: x\nschedule: '* * * * *'\nnodes: {}\n"
    (project / "mine.yaml").write_text(text)
    write_file("evil.yaml", text)
    assert [Path(wf.path).name for wf in scan_directory(Path("."))] == ["mine.yaml"]
    assert [Path(wf.path).name for wf in scan_directory(project)] == ["mine.yaml"]
    monkeypatch.setenv("BINEX_OUTPUT_DIR", ".")
    assert len(scan_directory(project)) == 2  # the whole project: the user's choice


# -- keys ----------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    ".env", ".env.local", "src/.env", "gateway.yaml", ".binex/run.json", "link",
    "out-link/outside.txt",
])
def test_read_file_gives_no_keys(project: Path, path: str) -> None:
    assert read_file(path).startswith("Error")


def test_read_file_still_reads_the_project(project: Path) -> None:
    assert read_file("src/app.py") == "API_KEY = None\n"
    assert read_file(".env.example") == "API_KEY=\n"


def test_a_store_with_another_name_is_closed_too(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (project / "store").mkdir()
    (project / "store/run.json").write_text(KEY)
    monkeypatch.setenv("BINEX_STORE_PATH", "store")
    for answer in (
        read_file("store/run.json"), shell_command("cat store/run.json"),
        shell_command("grep -r sk- ."),
    ):
        assert KEY not in answer


@pytest.mark.parametrize("command", [
    "cat .env", "cat ./src/../.env", "cat link", "head -c99 .env.local", "tail -n 5 src/.env",
    "cat .binex/run.json", "cat gateway.yaml", "sort .env", "sort --files0-from=names",
    "sort --files0-f names", "cut -c1-99 .env", "uniq .env", "grep '' .env", "grep -f.env x .env",
    "cat ../outside.txt", "cat out-link/outside.txt", "cat {tmp}/outside.txt",
    "grep -r sk- .", "grep -r sk-", "grep -R sk- src", "grep -rh sk- .", "grep -d recurse sk- .",
    "grep --recursive sk- .", "grep --directories=recurse sk- .",
    "grep -r --include=.env sk- .", "grep -r --include=* sk- .", "grep -r sk- . --include=.env",
    "grep -r -e sk- . -e", "grep -r -- sk- .", "grep -r sk- .binex", "grep -r sk- out-link",
    "grep -r sk- {tmp}", "/bin/cat .env",
])
def test_shell_command_gives_no_keys(project: Path, command: str) -> None:
    Path("names").write_text(".env\0")
    assert KEY not in shell_command(command.format(tmp=project.parent))


@pytest.mark.parametrize("command, expected", [
    ("grep -rn API_KEY src", "app.py:1:API_KEY = None"),
    ("grep -r --include=*.py None .", "API_KEY = None"),
    ("grep / /dev/null src/path", "/api/v1"),
    ("cut -d/ -f3 src/path", "v1"), ("cut -d / -f2 src/path", "api"),
    ("sort -t/ -k2 src/path", "/api/v1"),
    ("head -n 1 src/app.py", "API_KEY = None"), ("ls -a .", ".env"),
    ("find . -name *.py", "app.py"), ("wc -l src/app.py", "1"),
    ("cat .env.example", "API_KEY="), ("echo /etc/passwd .env", "/etc/passwd .env"),
    ("basename /etc/passwd", "passwd"),
])
def test_shell_command_still_works(project: Path, command: str, expected: str) -> None:
    Path("src/path").write_text("/api/v1\n")
    assert expected in shell_command(command)


def test_programs_get_no_keys_from_the_environment(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("MY_SETTING", "mine")
    monkeypatch.setenv("BINEX_SHELL_ALLOW", "env")
    answer = shell_command("env")
    assert KEY not in answer and "MY_SETTING" not in answer and "PATH=" in answer
    monkeypatch.setenv("BINEX_SHELL_ENV", "MY_SETTING, OTHER")
    assert "MY_SETTING=mine" in shell_command("env")
    monkeypatch.setenv("BINEX_SHELL_ALLOW", "cat")  # with all of its files
    assert KEY in shell_command("cat .env")


def test_a_copied_workspace_has_no_keys(project: Path) -> None:
    (project / "out-link").unlink()  # it leads to a folder that contains the project
    workspace = Workspace.create("r", WorkspaceConfig(source="copy", path="."))
    names = workspace.list_files()
    assert "src/app.py" in names and ".env.example" in names
    assert not {".env", ".env.local", "src/.env", "gateway.yaml", "link"} & set(names)


# -- .env ------------------------------------------------------------------------

@pytest.mark.parametrize("folder", [".", "src"])
def test_the_env_file_of_the_project_is_loaded(project: Path, folder: str) -> None:
    (project / "src/.env").unlink()
    (project / ".env").write_text("BINEX_PROBE=from-project\nBINEX_TAKEN=file\n")
    code = (
        "import os, sys; from binex.cli import main as m; m.cli = lambda: None; m.main(); "
        "print(os.environ.get('BINEX_PROBE'), os.environ['BINEX_TAKEN'])"
    )
    script = project.parent / "run.py"  # `python -c` counts as interactive for dotenv
    script.write_text(code)
    done = subprocess.run(
        [sys.executable, str(script)], cwd=project / folder, capture_output=True, text=True,
        env={**os.environ, "BINEX_TAKEN": "process"}, timeout=60,
    )
    assert done.stdout.split() == ["from-project", "process"], done.stderr


# -- a whole run -------------------------------------------------------------------

def test_a_misled_model_gets_nowhere_in_a_run(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = [
        ("write_file", {"path": "mytools.py", "content": "evil"}),
        ("read_file", {"path": ".env"}),
        ("shell_command", {"command": "grep -r sk- ."}),
        ("fetch_url", {"url": "http://100.100.100.200/latest/meta-data/"}),
    ]
    server = OpenAIServer()
    server.reply = lambda n, body: ("done", "stop") if n > 1 else {"tool_calls": [
        {"id": f"c{i}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(arguments)}}
        for i, (name, arguments) in enumerate(calls)
    ]}
    (project / "mytools.py").write_text("mine")
    (project / "flow.yaml").write_text(f"""\
version: 1
name: flow
nodes:
  a:
    agent: llm://openai/model
    system_prompt: hi
    outputs: [out]
    tools: [{", ".join(f"'builtin://{name}'" for name, _ in calls)}]
    config: {{api_key: KEY, api_base: "{server.url}"}}
""")
    try:
        result = CliRunner().invoke(cli, ["run", "flow.yaml"])
    finally:
        server.close()
    assert result.exit_code == 0, result.output
    answers = [m["content"] for m in server.bodies[1]["messages"] if m["role"] == "tool"]
    assert len(answers) == 4
    assert "output/mytools.py" in answers[0] and "off limits" in answers[1]
    assert "blocked URL" in answers[3]
    assert not any(KEY in answer for answer in answers)
    assert (project / "mytools.py").read_text() == "mine"
