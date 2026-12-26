# binex ui

## Synopsis

```
binex ui [OPTIONS]
```

## Description

`binex ui` launches the Binex web dashboard in your browser. The dashboard provides:

- **Runs Dashboard** — view, filter, and search all workflow runs
- **Workflow Editor** — create and edit workflow YAML with live validation
  - **Tool Picker** — add built-in tools, MCP server tools, or custom Python tools to LLM nodes
  - **Collapsible sections** — Model, Prompt, Tools, Advanced for each LLM node
  - **Workflow Settings** — configure MCP servers (stdio/HTTP) and cron schedules
- **Scaffold** — generate workflows from DSL patterns or templates
- **Run Detail** — inspect nodes, artifacts, costs, and execution timeline
- **Compare & Bisect** — diff two runs or find where they diverge
- **Live View** — watch a running workflow in real time with SSE updates
- **Scheduler** — manage cron-based workflow scheduling
- **Cost Dashboard** — cost trends, breakdowns, and budget status

The server reads data from the same `.binex/` store used by the CLI.

### Running and cancelling

Starting a run opens its live page at once; the workflow runs in the background
inside the server process.

**Cancel Run** stops it: running nodes are interrupted, no new node starts, and
a question waiting for your answer is closed. The run is stored as `cancelled`
with the cost recorded so far, and `binex resume <run_id>` can continue it.

- A synchronous Python tool that is already executing finishes on its own, but
  its result is not used.
- Only runs started by this server can be stopped here. For a run started in a
  terminal, or before the server was restarted, the page says so and leaves its
  status alone; `binex cancel <run_id>` marks such a run as cancelled.
- Stopping the server cancels the runs it is executing.

### Resume, replay and re-run

A run that did not complete has a **Resume** button. It continues in a new run:
finished nodes are not executed again, like with [`binex resume`](resume.md). A
run that is marked `running` but does not belong to this server can be resumed
from its live page after a confirmation. Do that only if its process is gone.

**Replay** (in the Debug tab) starts again from one node, with another model or
system prompt if you change them. The prompt field shows what the run was given,
and what it shows is what will run, even if the workflow file has changed. If a
node *before* the replayed one has changed since the run, the dialog names it:
its old result would be reused. Choose **Replay anyway**, or replay from that node.

**Re-run** starts the current workflow file from the beginning. If the workflow
uses `${user.*}` variables, it first shows the values this run was given, so you
can change or confirm them. A value that cannot be determined must be filled in.

**Run** in the editor and **New Run** on the Dashboard ask for the same variables
before the workflow starts. A workflow without variables starts at once.

A resumed or replayed run links to its original on the Overview tab.

### First-run guided tour

The first time you open the dashboard with an empty store (no runs yet), a short
5-step guided tour points out the key areas — sidebar navigation, the Editor, the
Scaffold generator, running a workflow, and inspecting the results. It appears
only once; skipping or finishing it is remembered in your browser's
`localStorage`, so it won't reappear. You can re-launch it anytime with **"Take
the guided tour"** at the bottom of the help panel (the **?** button at the bottom of the sidebar).

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `--port` | `8420` | Port to serve on |
| `--host` | `127.0.0.1` | Host to bind to |
| `--dev` | off | Dev mode — proxy frontend requests to Vite dev server |
| `--no-browser` | off | Don't open the browser automatically |

## Examples

```bash
# Launch with default settings (opens browser at http://127.0.0.1:8420)
binex ui

# Use a custom port
binex ui --port 9000

# Headless mode (CI, remote server)
# The UI has no login: whoever reaches it can run workflows with your API keys
binex ui --host 0.0.0.0 --no-browser

# Development mode (requires `cd ui && npm run dev` in another terminal)
binex ui --dev
```

## Troubleshooting

**Port already in use:**

```bash
# Find what's using the port
lsof -i :8420
# Use a different port
binex ui --port 8421
```

**No runs showing up:**
Make sure you've run workflows with `binex run` first. The UI reads from `.binex/` in the current directory.

**Blank page after launch:**
If the pre-built frontend assets are missing, rebuild them:
```bash
./scripts/build-ui.sh
```

## Visual editor and your YAML

The visual editor changes only what you change. Fields it has no form for, such as `when`, `cache` or
`retry_policy`, and your comments stay as you wrote them. Without edits, switching between **YAML** and **Visual**
leaves the text untouched.

| In Visual mode | In the YAML |
|---|---|
| Rename a node | The node and every reference to it: `depends_on`, `inputs`, `when`, `foreach`, `back_edge` |
| Connect two nodes | Adds `depends_on` and an input; existing inputs stay |
| Delete a node or a connection | Removes the dependency and the inputs that came from it. A `when` that refers to it stays, so validation reports it instead of the condition silently disappearing |
| Set **Budget Limit** | Writes the node's `budget` |
| Edit **Assertions** | Writes the node's `assertions` |

**Assertions** in the node form sets up a judge (rubric, model, where the verdict is, limits) and the checks
`contains`, `lacks`, `matches`, `min_length` and `max_length`. Other fields, such as `cost_max` or `rpm`, are
set in the YAML; the form names them and keeps them. An assertion without a rubric or a value is not written
to the file. See [Node assertions](../eval.md#node-assertions). On a pattern node they check
the output of its last step.

If two nodes get the same name, the status bar says so and the YAML is not updated until you fix it.
