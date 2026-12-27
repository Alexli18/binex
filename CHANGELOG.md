# Changelog

## v0.11.4

### Security

These need a node with the named tool that reads a text of somebody else, for example a web page.

- **A model with `write_file` could run any code.** It could replace every file of the project except `.git`, also a Python module that Binex loads as a tool, or add a workflow with a `schedule`, which a running scheduler starts. It now writes only into `output/`, and the scheduler does not look there.
- **A model could read the API keys** in `.env` with `read_file` and `shell_command`, and a program started by `shell_command` got them in its environment. Files with keys (`.env*`, `gateway.yaml`, `.binex/`) are refused now, `shell_command` reads only files of the project, and its programs get no keys. A workspace with `source: copy` no longer contains these files.
- **`fetch_url` and `http_request` could be led to internal addresses.** The name in the URL was looked up twice, for the check and for the connection, and the DNS server of an attacker could answer differently (DNS rebinding). Addresses in `100.64.0.0/10` (Tailscale, metadata of Alibaba Cloud) were not blocked at all. Binex now connects to the address it has checked, and only to public ones.

### Changes

- **`write_file` writes into the folder `output/`**, no longer next to the workflow. `BINEX_OUTPUT_DIR` names another folder; `BINEX_OUTPUT_DIR=.` brings the old behaviour back. `read_file` finds the files there under the same name. The scheduler ignores workflows in this folder unless you add them with `binex scheduler add`.
- **`shell_command` no longer reads files outside of the project.** `BINEX_SHELL_ALLOW=cat` permits it for `cat`. If a program needs a variable of the environment, name it in `BINEX_SHELL_ENV`.

### Fixes

- **The `.env` of the project is loaded wherever Binex is installed.** It was looked for next to the installed package, so with `pipx` or another virtual environment it was ignored. Now it is the one in the current directory or the nearest directory above it. If Binex took a `.env` from the folder of its virtual environment so far, copy it to your project.

## v0.11.3

### Security

- **The web UI server returned any file of the computer that its user can read.** A request with an absolute path or `..` left the folder of the app. The workflow API could also read and write in a folder next to the project whose name starts with the name of the project. Both are refused now. All versions from 0.5.0 on are affected.
- **A model could run any command through two built-in tools.** `calculator` allowed access to attributes of any object, which leads to the whole Python interpreter, and `shell_command` allowed `find -exec`, `find -delete` and other options that start programs or write files. Give a node one of these tools, and whoever influences its input could use it. Both are refused now. `BINEX_SHELL_ALLOW=find` permits all options of `find`.
- **A model fallback sent the API key of the node to another provider.** With `api_key` in the config of a node and a fallback at a different provider, that provider received the key, and `api_base` still pointed to the first one. If you used both, replace the key. A fallback at another provider now takes its key from the environment. The same happened with `binex replay --agent`, with the model of a single step of a pattern and with the MCP tool `replay_node`.
- **Other web sites could act on a running `binex ui`** through the browser of its user, for example cancel a run or stop the scheduler, and with DNS rebinding also read its answers. The server now refuses changes that come from another site and requests under an unknown public host name. If you open the web UI under your own domain, set `BINEX_UI_ALLOWED_HOSTS`.

- **An imported trace or an agent could put a file of the computer, or a page with its own script, into the web UI.** The preview of a binary output read the file that the output named, and served it under the type that the output named. With `binex collect` running, a web page could send such a trace, and its script could then do everything that the web UI can. Only stored outputs are read now, HTML is offered as a download, and the collector, the gateway and the reference agents refuse requests of web pages. Versions from 0.8.0 on are affected.
- **A model with write access to a workspace could run any command** by writing `.git/config`, because Binex runs git there after each node. The file tools of the workspace and the built-in `write_file` refuse `.git` now.

### Features

- A judge calibration can be started from the Calibration tab of the Eval page. The estimated cost and minimum duration are shown before anything is spent, the judging goes on when the page is closed, and Stop keeps a report on what was judged already. (#201)
- The Eval page filters executions by suite and compares two executions of one suite: which cases regressed, improved or are only in one of them, both pass rates with 95% intervals, and the exact McNemar p-value, as in `binex eval compare`. A comparison has its own link. New endpoint: `GET /api/v1/eval/compare?a=&b=`. (#179)
- The Eval page shows which run is the baseline of a case now, and "Make baseline" blesses a run or a single trial after a confirmation. A run of another suite or case is refused, as in `binex eval bless`. New endpoint: `POST /api/v1/eval/baselines`. (#179)
- The Debug view of a run shows the tool calls an LLM node made: round, name, arguments, result and error. `GET /api/v1/runs/{id}/debug` returns them as `tool_calls`. (#179)
- `defaults.deadline_ms: null` switches the deadline off. `binex run` and `binex validate` warn when a `defaults` block without `deadline_ms` brings the built-in 120 s with it. The limits themselves have not changed. (#217)

### Changes

- **`binex gateway` listens on port 8421 by default, no longer on 8420.** 8420 is also the default of `binex ui`, so the two could not run side by side. `binex gateway status` and `binex gateway agents` ask 8421 as well. If you rely on the old port, set `port: 8420` in `gateway.yaml`. (#250)

- The web UI is built with vite 8 (was 5), and the other development tools with known advisories are updated. The built UI now needs a browser from 2023 or later (Chrome 111, Firefox 114, Safari 16.4). Building it from source needs Node.js 20.19+ or 22.12+. (#243)

### Fixes

- **The scheduler runs workflows.** Every scheduled run failed with "No adapter registered", and its id in the history did not exist. The history is stored after every run, not only at the end, the scheduler notices changed and deleted workflow files, and Ctrl+C ends it at once if nothing is running (a second Ctrl+C cancels the runs). Run ids now end with four more characters. (#254)
- **`resume` finishes a review loop correctly.** A run stopped in the second review reused the first one, so the rejected draft was published and the run was reported as `completed`. Nodes that ran on an outdated input run again, a loop stopped between two rounds goes on with the next round, and the rounds already done count toward `max_iterations`. (#256)
- `resume` counts the spend of a killed run toward the budget. It was forgotten, so a `stop` budget could be exceeded. (#260)
- `replay` runs a failed node before `--from` again and says so. It was recorded as completed, and the next node ran without its output. `--agent` for a node that is reused, or that does not exist, is an error now; it was ignored. (#257, #273)
- `replay` and `resume` start with the files that the reused nodes left in the workspace. The nodes got an empty workspace. If the workspace of the earlier run is gone, they refuse. (#258)
- `foreach` nodes honour the other settings of a node. `when` was ignored, the workers had no access to the workspace, `cost.estimate` was not checked against the budget, a loop around the node never started its second round, and a second `resume` paid for all workers again. `budget` of the node now limits each worker. (#259)
- **A node next to a loop runs on the last round.** If `translate` used `draft` while `review` could still send `draft` back, `publish` got the final draft with the translation of the first one. Such a node now starts when the loop is over. (#273)
- **`--cache` no longer reuses human answers.** The second run of a workflow with `human://approve` was approved without asking anyone. Set `cache: true` on the node to get the old behaviour; `--offline` still replays recorded answers. (#276)
- Loops and limits: the answer "fail workflow" at the maximum of iterations stops the run; a node budget in a loop counts the spend of earlier rounds once, not twice; with `heartbeat_timeout_ms`, `deadline_ms` is a hard limit and an error of the node keeps its text; an assertion added to a cached node is checked on the cached output. (#273)
- **Suite asserts without `node` check the last node, as documented.** They checked the outputs of all nodes together: `contains` passed when only a draft had the text, and `json_path` failed on every workflow with more than one node. **Verdicts of your suites can change.** (#261)
- **`bisect` no longer calls runs identical when an output became empty or `false`**, or when texts differ within the threshold. Only nodes that depend on the root cause count as affected, in `diagnose` too. The similarity of long texts is right: a table without one of its 200 rows scored 0.007, now 0.998. A single changed letter in a long output no longer passes `--min-similarity 1.0`. Similarity values of long texts can change; check your thresholds. (#263)
- Asserts and judges see non-ASCII text in structured outputs as it is. `contains: "Москва"` failed on `{"city": "Москва"}`. (#264)
- A run served from the cache shows its outputs in `run`, `debug`, `artifacts list`, `export --include-artifacts`, `explore`, the web UI and the MCP server. The same for reused nodes of a replay. (#265)
- `eval bless` finds new runs in a store with more than 500 runs, and `--case` with an unknown name is an error. The MCP tool `list_runs` returns the newest runs; it returned the oldest. (#262)
- Error messages instead of tracebacks: model output with brackets such as `[/INST]` in `diff` and `bisect`, `replay` and `resume` with a deleted workflow file, broken YAML in `eval golden` (exit code 2) and at a commit of `bisect history` (skipped), thresholds out of range and malformed suites. (#266)
- **`a2a://` agents receive the whole node.** The values in `inputs` never arrived, so the planner that ships with Binex planned an empty query and the run ended as `completed`. They now come as a last artifact of type `inputs`. `system_prompt` was lost behind a gateway, and `skill` was missing without one. `a2a://localhost:8001` works without `http://`, and so does a gateway endpoint that ends with a slash. (#267)
- An `a2a://` node can run longer than 30 seconds: `routing.timeout_ms`, else `deadline_ms`, sets the limit. The error says what happened and what to raise; it was empty. (#267)
- Nodes that use the same `cao://`, `a2a://` or plugin agent each keep their own `cao:`, `routing:` or `config:`. All of them got the settings of the first. (#272)
- CAO sessions are closed after a successful run, a retry creates the session that could not be created before, and `inputs` reach an agent that also has a `system_prompt`. (#272)
- **`import otel` and `collect` read what real instrumentations write.** OpenInference, OpenLLMetry and OpenTelemetry's own conventions were tested with real exports: messages spread over many attributes, `gen_ai.input.messages`, and `gen_ai.usage.input_tokens` were missed, so runs had no prompts, no tokens and cost $0. (#270)
- `collect` stores failed spans from protobuf clients as failed, not as completed, uses their trace ids, and no longer loses a trace whose id contains a `/`. (#269)
- A `python://` tool runs the code next to its own workflow. In the web UI, the scheduler and the MCP server, two projects with a `mytools.py` each both got the first one, and an edited file was not read again. (#268)
- MCP servers in a workflow: an error of a tool counts as an error, all pages of the tool list are read, and a server that died is started again. (#274)
- `python://` tools announce `list[str]`, `int | None`, `dict[str, int]`, `Literal` and other types to the model as they are, no longer as a string, and `**kwargs` is not a required argument. A model served by an OpenRouter router has no price; it was −1 per token. (#274)
- **MCP server: `replay_node` with a human node no longer blocks the server.** It waited for an answer on the channel that carries the MCP messages. The answers come from the new parameter `inputs`; without one the node fails and says so. In `run_workflow` and `eval run`, `human://output` returns the result, not the scripted input. Commands of `shell_command` and of `command` asserts no longer read the input of the process. (#271)
- An attempt that is stopped by a deadline, cancelled, or fails in a repair request records what the replies before that have cost. It recorded $0. (#274)
- Structured output is repaired with `--stream` too, which is the default in a terminal. (#274)
- Options that were ignored: `debug --json` with `--errors` and `--node`, `run -v` with `--gateway`, `eval run --json` with `--format github` (annotations go to stderr). `export` refuses a run id together with `--last`, and `--last` below 1. `cost simulate` works on the last node and keeps the price of judges, and `diagnose` reports a run that stopped at its budget. (#275)
- `workspace: ./dir` no longer touches a git repository of yours. If the folder was a worktree or a submodule, the run committed to its branch and changed `user.name` and `user.email`; check `git log` for commits named "workspace: baseline" or "node: …". The copy now leaves out `.git` and `.binex`, so `workspace: .` works too. (#255)
- The YAML editor of the web UI works without internet access. It downloaded Monaco from a CDN and ran it from there; now Monaco (0.58.0) is part of Binex and loads when the YAML editor is opened. The built UI grows from 2.8 MB to 7.3 MB. (#242)
- The editor no longer empties a file. Cmd+S while a file was loading, or when it could not be read, saved an empty text over it. A file that cannot be opened now shows the reason, and a failed Save or Run says so instead of doing nothing. Undo stays within the open file. (#252)
- If several nodes ask for your input at the same time, the live page shows the questions one after another. It kept only the last one, and the run waited for the others until the page was reloaded. (#252)
- The Scheduler page shows the history, today's numbers and the last run of each workflow. It expected data that the server did not send. The scheduler no longer searches `node_modules`, `.venv` and other dependency folders at the top of the project for workflows. (#252)
- The "Blank" template sends its prompts to the model. It used a field that Binex ignores. (#252)
- The Lineage page works for replayed and resumed runs and shows the outputs they reused. (#252)
- "Compare with previous" works, a CSV export is saved as the `.zip` it is, "Edit" opens the built-in example that was run, and "Start Gateway" says when the port is already in use. An unknown `/api/` address returns 404 instead of the page. (#252)
- `binex run` no longer warns "--var not referenced in workflow" about a variable that the workflow uses. It looked for the variables after their values had been put in place, and only in `inputs`. (#252)
- `binex bisect` shows a node that ran in under a millisecond as `0ms`, not as `skipped`. (#252)
- `binex debug` and the Debug view call a skipped node by its name instead of `<skipped-1>`. Runs without a stored workflow snapshot keep the number. (#252)
- The web UI makes no requests to Google Fonts: its font is part of Binex. (#251)
- The Gateway page of the web UI works. It looked for the gateway on a fixed port that the gateway did not use, "Start Gateway" started it on the port of the UI itself, where it stopped at once without a word, and the list of agents was always empty. The page now takes the address and the API key from the project's `gateway.yaml`, lists the agents, and says why a gateway cannot be reached or started. Its example of a `gateway.yaml` had fields that the gateway does not read. (#250)
- Binex can use its own gateway when API keys are on. A project with a `gateway.yaml` that has an `auth` block failed on every `a2a://` node; the gateway embedded in `binex run` no longer asks for a key. For a standalone gateway, `binex run --gateway` and `binex gateway agents` send the key from the new variable `BINEX_GATEWAY_API_KEY`. (#244)
- A loop makes progress with the node cache on. If the repeated node had the same prompt and inputs as in the round before, `--cache` and `cache: true` gave it the answer that had just been rejected, until `max_iterations` accepted that answer and the run ended as `completed`. Each repeat now has its own cache entry, so the next run takes every round from the cache. Existing entries stay valid for the first round; `--offline` needs one new recording of such a loop. A cached round also shows its own assertion results, not those of the last round. (#247)
- Every round of a loop keeps its output. With adapters that name an artifact after its node (LangChain, CrewAI, AutoGen, CAO), the next round overwrote the last one, so the Debug view, lineage and the node cache showed the final output for every round. From the second round on, the id gets the round: `writer_output`, `writer_output-r2`, `writer_output-r3`. Runs without loops are unchanged. **If a chain or plugin looks up its inputs by artifact id inside a loop, expect the new ids.** (#235)
- `diff`, `bisect` and the asserts of `eval run` read each output from the run it belongs to. With adapters that name an artifact after its node (LangChain, CrewAI, AutoGen, CAO), `diff` and `bisect` compared an output with itself and reported no change, and an assert of a parallel eval case could check the output of another case. (#233)
- The node cache returns the output of the run that was cached. Adapters that name an artifact after its node (LangChain, CrewAI, AutoGen, CAO) give every run the same artifact ids, and a hit could return the output of another run, or even of another workflow, with the run still reported as `completed`. (#230)
- Replay and resume pass on the output of every reused node. A replay of a replay, a second resume, and a replay of a run that took nodes from the cache ran the next node without its inputs and still reported `completed`. If such an output is no longer stored, Binex now refuses before it creates a run. (#227)
- A node reused from the cache, by replay or by resume keeps its tool calls, each marked with the run that made it (`reused_from`). Until now `tool_not_called` passed and `tool_called` failed on a cached node, whatever the agent had done. The Debug view links such a call to that run. (#223)
- A node that fails after calling tools (too many tool rounds, an empty final reply, a provider error) keeps the calls of its last attempt. The replies paid for before "Exceeded max tool rounds" or a provider error now count towards the run's cost and budget. (#223)
- `latest` works as the run id in every command that takes one: `trace`, `diagnose`, `cost`, `artifacts list`, `export`, `replay`, `resume`, `cancel`, `diff`, `bisect`, `workflow compare` and `explore`. Until now only `debug` understood it, although the help of `diagnose` and the docs of `export` promised it. (#220)
- A node stopped by its deadline says so: how long the limit was and where it was set. The error text was empty, and `binex diagnose` could not recognize a timeout. (#217)
- `BINEX_DEFAULT_DEADLINE_MS`, `BINEX_DEFAULT_MAX_RETRIES`, `BINEX_DEFAULT_BACKOFF` and `BINEX_REGISTRY_URL` are removed. They never had an effect; if one is set, Binex now says so on stderr. The matching attributes of `binex.settings.Settings` are gone too. (#217)

## v0.11.2

*2026-12-26 — Security release: Binex no longer opens ports to the network by default. If you use the Docker Compose files, `binex dev` or `binex gateway`, please upgrade. The database schema does not change.*

### Security

- `docker/docker-compose.yml` (`binex dev`) and `docker/docker-compose.webui.yml` publish their ports on `127.0.0.1` only. Until now every port was open on all interfaces of the host without authentication. This matters most for the Web UI: whoever reached it could run workflows with your provider keys. If you ran `docker-compose.webui.yml` on a host that others can reach, check your provider accounts and consider replacing the keys. `BINEX_BIND_ADDRESS=0.0.0.0` opens the Web UI and the agents again.
- `binex gateway` and `python -m binex.registry` listen on `127.0.0.1` by default instead of `0.0.0.0`. **If other hosts use your gateway, set `host` in `gateway.yaml` or pass `--host`.** The gateway warns when it is open to the network without `auth`.
- The reference agents can require a bearer token (`BINEX_AGENT_TOKEN`). `a2a://` nodes and the gateway send the tokens listed in `BINEX_A2A_TOKENS`, each only to its own agent.

### Fixes

- `binex dev` starts again. The image of the agents could not be built since v0.3.0, because its Dockerfile did not copy `README.md`.

## v0.11.1

*2026-12-22 — Fixes `binex eval run --parallel`, which could fail cases that never ran, or hang. If you use `--parallel`, in CI above all, please upgrade. The database schema does not change.*

### Fixes

- `binex eval run --parallel` no longer fails cases with `duplicate column name` or `Safety level may not be changed inside a transaction`, and no longer hangs. The cases opened the same database at the same time; it is now opened once, and migrations are safe between processes. The results table also prints why a case failed, and an agent without an adapter fails its case instead of stopping the whole suite with a traceback. (#213)
- The visual editor places parallel nodes side by side. They were drawn in one column, so a fan-out looked like a chain. (#215)
- The help button moved to the bottom of the sidebar. It covered part of "New Run" and "Diagnose". The case table on the Eval page fits a 1280 px window. (#216)

### Documentation

- The README describes 0.11: testing agents, measuring an LLM judge, budgets, cancel and resume. Four environment variables that have no effect are no longer listed. `binex --help` links to the real documentation.

## v0.11.0

*2026-12-22 — The web UI can cancel, resume and replay runs, shows judge verdicts, and no longer drops fields when you edit visually. Patterns repeat as documented, and concurrent nodes stay within the budget. Read the upgrade notes: some workflows cost more, run longer or need a small change.*

### Upgrade notes

**API**
- `POST /api/v1/runs` and `POST /api/v1/runs/replay` answer at once with `status: "running"`. Scripts that read the final status from the response must poll `GET /api/v1/runs/{id}`. (#182, #183)

**Workflows that may stop loading**
- A pattern node with `foreach`, `back_edge`, `workspace` or another unsupported field, or with an unknown step or step key in `config.steps`. They were ignored; the error names them. (#199)
- A negative `max_retries`. (#191)

**Workflows that may cost more or give other results**
- `reflexion` and `plan_execute` really repeat now, up to `max_iterations` times (default 3). (#204)
- Assertions on a pattern node are checked: a run can fail on them, and their judges are paid for. (#197)
- Several pattern steps get more input, e.g. `refine` now sees the draft. (#207)
- Nodes with the same model use their own `temperature`, `max_tokens`, `api_base` and `api_key`. **If you set `api_base` on one node only, for example for a local server, set it on every node with that model; the others now call the provider's default address.** (#206)

**Workflows that may take longer**
- With a budget and `policy: stop`, parallel nodes wait for each other when their estimates do not fit into the budget together. (#150)

**Data**
- The database is upgraded on first use, after an automatic backup next to it. `binex eval calibrate` now stores the judged outputs in it; `--no-save` turns this off. (#180, #181)
- Replaying a pattern run made by an older version can require `--allow-drift`. (#207)

### Features

- **Case details on the Eval page.** A case expands to show each assert with its status and reason (including the judge's), every trial with a link to its run, and the judge cost. The execution header shows the pass rate with its 95% interval, assert counts by status, and pass@k / pass^k for repeated trials. The pass rate now matches the CLI: a case without a baseline is not a failure. (#179)
- **Resume in the web UI.** An unfinished run has a **Resume** button: it continues in a new run and does not execute, or pay for, finished nodes again. A run left `running` by a dead process can be resumed after a confirmation. Also as `POST /api/v1/runs/{id}/resume`. Resumed and replayed runs link to the run they came from. (#183)
- **Replay with another prompt.** The prompt edited in the replay dialog is now used; it used to be ignored silently. The API takes it as `prompt_swaps`. If a node before the replayed one has changed since the run, the dialog names it and offers "Replay anyway". (#183)
- **Judge calibration reports are saved and shown.** `binex eval calibrate` stores its report, and the Eval page has a **Calibration** tab: rates with intervals, confusion matrix, and every disagreement with the output, the human label and the judge's reason. **The judged outputs are stored in the local database; `--no-save` turns this off.** The database gets one new table, after the usual automatic backup. (#180)
- **Assertions in the node form.** The visual editor sets up a judge (rubric, model, verdict position, limits) and simple checks. Fields without a form and comments stay as they are in the YAML. (#181)
- **Assertion results are recorded and shown.** Every assertion of a node, passed ones included, is stored with its status and reason; for a judge also the rubric, model and cost. They appear in the run's Debug tab and in `binex debug` (also `--json`). Nodes reused by cache, replay or resume show the result of the run that checked them. Runs made by older versions say "not recorded". The database gets one new column, after the usual automatic backup. (#181)
- **`--var` for `binex replay` and `binex resume`.** Overrides a workflow variable of the original run. (#183)

### Fixes

- **The visual editor no longer drops workflow fields.** Switching to Visual and editing used to rewrite the file without budgets, assertions, conditions, defaults, descriptions and comments. The editor now patches only what you changed; without edits the text stays byte for byte. Renaming a node updates every reference to it. (#178)
- **Budget Limit in the node form works.** It wrote `config.budget_limit`, which nothing reads; it now writes the node's `budget`. Files that still have the old key show a note in the form: the limit in them was never enforced. (#178)
- **Patterns built in the editor load.** Their model and steps were saved where the backend does not look, so the workflow failed validation. Editing such a node moves them to `agent` and `config.steps`. (#178)
- **Unsaved YAML survives switching to Visual**, a 30-minute CAO timeout is no longer turned into 60, and changing the schedule or MCP servers in YAML mode no longer rebuilds the file. (#178)
- **The Eval page shows stored executions.** Every execution written by `binex eval run` made the API answer 500, and the page showed that as "No eval executions yet". Failed requests are now shown as errors, and one damaged stored result no longer hides the others, on the page or in `eval history`. (#177)
- **Cancel Run stops the run.** It used to change only the stored status: the workflow kept running and spending, and ended as `completed`. Now running nodes are cancelled, no new node starts, a pending question to the user is closed, and the run stays `cancelled` with the cost recorded so far. For a run of another process the UI says it cannot stop it, instead of reporting success. (#182)
- **Every run started in the UI has a live page.** `POST /api/v1/runs` now starts the run in the background and returns `status: "running"` at once for every workflow, not only for those with `human://` nodes. **Scripts that read the final status from this response must poll `GET /api/v1/runs/{id}` instead.** An invalid workflow is still refused with 422. (#182)
- **Interrupted runs are no longer stuck as `running`.** Ctrl-C in `binex run`, stopping the `binex ui` server, or a crash of the engine now leaves a final status. MCP servers and adapters are released in these cases too. (#182)
- **Replay and resume keep the run's variables.** Re-executed nodes used to get the literal `${user.topic}` instead of the value given with `--var`. The values are now read back from the stored workflow; if one cannot be determined, the command stops and asks for it instead of sending the placeholder to the model. Resume also no longer re-runs finished nodes only because their prompt contains a variable. (#183)
- **`POST /api/v1/runs/replay` answers at once**, with `status: "running"`, like `POST /runs`. **Scripts that read the final status from this response must poll `GET /api/v1/runs/{id}` instead.** Replays have a live page, can be cancelled, and can ask the user questions in the browser. (#183)
- **Debug shows the prompt the run was given**, with variables and prompt files filled in, not the current text of the workflow file. (#183)
- **Re-run keeps the run's variables.** It used to start the workflow without them. If the workflow uses variables, Re-run now shows the values of that run, to change or confirm; values that cannot be determined must be filled in. (#190)
- **`max_retries: 0` means one attempt.** The node used to fail without being called, with `exceptions must derive from BaseException`. A negative number is refused when the workflow is loaded. (#191)
- **Run in the editor and New Run ask for the workflow's variables.** The editor used to start the workflow without them, so its nodes got the literal `${user.topic}`. Both now show the same dialog as Re-run, which replaces the free-text field of New Run. A workflow without variables still starts at once. Also as `GET /api/v1/runs/variables?workflow_path=…`. (#193)
- **Assertions on a pattern node are checked.** They were silently dropped, so nothing was checked. Now they apply to the pattern's last step, whose output is the result. **A workflow with such assertions can start to fail, and its judges are now called and paid for.** (#197)
- **`concurrency` and `workspace` work in workflows with patterns.** One pattern node was enough to drop both settings for the whole workflow. (#197)
- **Built-in examples can be started from the web UI.** They were listed in a folder without workflows, but starting one answered 404. (#195)
- **Judges work with models that do not accept `temperature: 0`**, such as GPT-5, the o-series and `gemini-3.5-flash-lite`. Every verdict was an `error`; `diff --semantic` and `bisect --semantic` treated every text difference as unjudged. The parameter is now left out for them. New judge option `temperature` (`null`: never send it). (#176)
- **MCP servers are closed properly.** Every run with MCP tools logged `Attempted to exit cancel scope in a different task` and left the closing to chance. Two nodes that needed the same server at the same moment also started it twice. (#186)
- **The web UI no longer freezes on the first run or on opening Doctor.** Loading LiteLLM stopped every request and live page for a few seconds.
- **Patterns repeat.** `reflexion`, `plan_execute`, and `critic` / `debate` with `rounds` above 1 crashed on their last step after one pass, and the run still ended as `completed`. Now `rounds: 2` means two rounds, and `reflexion` / `plan_execute` repeat until their last step answers `DONE`, at most `max_iterations` times (default 3). **They can cost up to three times more than before.** Each round gets the previous result and the remarks on it. The result of these two is the work itself, not the review of it. `fsm` runs its states once. A hand-written `back_edge` with `when: "true"` works too. (#204)
- **Fields of a pattern node take effect.** `when` skips the whole pattern; `cache`, `tools`, `retry_policy`, `deadline_ms`, `fallbacks` and model settings such as `temperature` apply to every step; `output_schema` and `repair` to the step that writes the result. **A workflow with any other field on a pattern node (`foreach`, `back_edge`, `workspace`, ...), or with an unknown step or step key, no longer loads**: these were ignored. `binex run`, `resume` and `freeze` print a workflow that does not load as an error, not as a traceback. The examples in the documentation now load, and a test checks them. (#199)
- **`${pattern.output}` works** in `inputs`, `when`, `back_edge` and `foreach` of other nodes. It failed validation. (#205)
- **Nodes with the same model keep their own settings.** All of them used the `temperature`, `max_tokens`, `api_base` and `api_key` of the first one. **If you set `api_base` or `api_key` on one node only, set it on every node with that model: the others now go to the provider's default address.** (#206)
- **Pattern steps get what they work on.** `refine` and `revise` saw only the critique, not the draft; `verifier` did not see the plan; only the first `debate` agent or `best_of_n` variant got the node's `inputs`; all `scatter` workers got the same text without knowing which sub-task was theirs. **These steps now send more input tokens, and replaying a pattern run made by an older version can require `--allow-drift`.** (#207)
- **Inputs of a node come in the order of `depends_on`.** The order was random in every run, so the prompt of a node with several dependencies changed, and with `cache: true` it was called and paid for again. (#209)
- **Nodes that run at the same time no longer exceed the budget together.** With `policy: stop`, all ready nodes used to start against the same remainder. Now they start together only if their estimated costs fit; the others wait for the running ones and are not skipped. **Workflows close to their budget can take longer**; set `max_tokens` or `cost.estimate` on the nodes for a tighter estimate. `cost.estimate` used to have no effect. (#150)

## v0.10.0

*2026-12-22 — Judge options for reasoning models and rate-limited providers, and one retry loop shared by LLM nodes and eval judges. Read the upgrade notes: failing calls now behave differently.*

### Upgrade notes

- **Judge calls are retried.** A node `judge:` or a suite `llm_judge` that hits a rate limit, a 5xx, a timeout or a dropped connection is now tried up to 3 times before it becomes an `error`, so a judge outage takes longer to surface. Set `max_attempts: 1` in the judge options for the old behaviour. (#171)
- **Truncated judge replies are an `error`.** A judge reply cut at the token limit (`finish_reason: length`) used to count if it began with a verdict. (#171)
- **LLM nodes make fewer requests on failure.** A failing `llm://` call now makes at most 3 requests. It used to make up to 9 with OpenAI-compatible providers, because the SDK client retried inside each of our attempts. The wait between attempts now follows the server's `Retry-After` (at most 60 s). If you relied on the extra attempts, set a `retry_policy` on the node. (#172)

### Features

- **Judge options.** `judge_options:` (node) / `options:` (suite `llm_judge`): `max_tokens`, `reasoning_effort`, `extra_body`, `timeout`, `api_base`, reasoning-first verdicts (`verdict: last`), `max_attempts` and a requests-per-minute limit (`rpm`). `eval calibrate` honours them and reports retried requests. See [Judge options](https://alexli18.github.io/binex/eval/#judge-options). (#171)

## v0.9.0

*2026-12-22 — LLM judges you can trust and pay for honestly, an eval toolkit for reliability (repeated trials, confidence intervals, judge calibration, tool-call and environment asserts), and the fixes from the 2026-12 engineering audit. Read the upgrade notes: several checks got stricter.*

### Upgrade notes

- **Node assertions now see artifact content as JSON, not `str()`.** Node assertions (`assertions:` on a node) and eval suite asserts used to stringify a structured artifact differently — `str(dict)` versus `json.dumps` — so the same `contains:` check could pass in one and fail in the other. Both now use JSON, the form shown in artifact files and `--json`. A node assertion written against the single-quoted Python form (`contains: "'decision'"`) must switch to double quotes (`contains: '"decision"'`). Checks on bare values (`contains: approved`) are unaffected. (#138)

- **Custom node-assertion judges return a status, not a bool.** A `JudgeFn` passed to `binex.eval.evaluate_assertions` must now return `("passed" | "failed" | "error", reason)`. On `error`, return the bare cause; the `judge error:` prefix is added for you. (#145)

- **Eval gates are stricter — a suite that was green can turn red, correctly.** Each of these used to pass and now fails the case:
  - a case whose workflow run did not complete, even with a baseline and no thresholds;
  - an `llm_judge` that answers `"pass": "false"` or any other non-boolean (#144).

  One check moves the other way: a run that is cheaper or faster than its baseline no longer fails `max_cost_delta` / `max_latency_delta_ms`, because deltas are now signed (current − baseline). `EvalResult.total_cost` is now the actual cost of the runs (new per-case `cost` field), not the sum of absolute deltas, so dashboards reading it will see different numbers.

- **Replay and resume now behave like a normal run.** They execute on the orchestrator engine, so on replay `output_schema` (with repair and fallbacks), `when:` conditions, per-node budgets, concurrency limits, node cache and node `assertions:` all apply. Before, replay ignored them. A replay that used to succeed can now fail the schema gate or an assertion, or skip a node whose `when:` is false. Resume also accepts `foreach` workflows, which it used to reject as "topology changed".

- **Library users: one `Orchestrator` per run.** Calling `run_workflow` on an `Orchestrator` that is already running a workflow now raises `RuntimeError`. Concurrent runs on one instance used to silently corrupt each other's state. Every built-in caller already creates one orchestrator per run. `run_workflow` also no longer modifies the `WorkflowSpec` passed in, because it works on a deep copy.

- **`mcp>=1.19` is required.** The MCP server returns `CallToolResult` so that tool errors carry `isError`, and earlier `mcp` releases serialize that object as text. An environment that pins `mcp` below 1.19 will fail to resolve.

- **Judges now block on outputs they could not read in full.** A node assertion `judge:` or a suite `llm_judge` whose output is longer than 8000 characters used to pass on whatever the first 8000 showed; a `PASS` there is now an `error`. Workflows with long node outputs and a judge should set `judge_max_chars:` (node) / `max_chars:` (suite), or `BINEX_JUDGE_MAX_CHARS`, to cover the output. The eval-suite judge used to send the whole output, however long; it is now capped by the same limit. (#146)

- **Judge calls now count toward the budget.** A workflow with a `budget` and judge assertions spends more of it than before, because judge calls used to be free in the accounting. With `policy: stop`, a judge whose estimated call would exceed the remaining budget is not called, and the node fails with `assertion error: … judge skipped: would exceed budget …`. Raise `max_cost` to cover the judges. `RunSummary.total_cost` and `EvalCaseResult.cost` include judge spend; use `judge_cost` for the judges' share. (#147)

- **Empty model replies fail the node.** A workflow whose `llm://` node sometimes gets an empty reply (for example a reasoning model with a small `max_tokens`) used to "complete" with `null` output and now fails. Raise `max_tokens`, or set a `retry_policy` to try again. (#157)

- **Judges may answer `unknown`, and that fails the step.** The judge prompts now invite `UNKNOWN` when the output does not contain enough to decide. A judge that used to guess PASS on such cases now blocks the node or fails the case. Make the rubric answerable from the output, or give the judged node the context it needs. `AssertResult.status` and `binex.eval.JudgeStatus` gain the value `"unknown"`, so code that matches on these statuses must handle it. (#154)

- **`eval bless` no longer blesses a failed run by default.** Without `--run`, it picks the last *passing* trial of the latest suite execution that ran the case. When that execution has none, it skips the case with a message instead of blessing the latest (failed) run. Use `--run <id>` to bless a specific run. (#151)

- **Sync tools run in a worker thread.** A user `python://` tool written as plain `def` now runs outside the event-loop thread. A tool that must stay on the loop thread (it touches the running loop, or uses a library that is not thread-safe) should be marked `@tool(inline=True)` or rewritten as `async def`. (#166)

- **The database is backed up before a schema upgrade.** The first time this version opens a `.binex/binex.db` written by an older release, it copies the file to `.binex/binex.db.pre-migration-v<N>.bak` before migrating. Expect one such file per existing store after upgrading; it is safe to delete once you are satisfied. If the backup cannot be written (for example, the disk is full), Binex stops with the error and leaves the database untouched. To roll back, stop Binex and copy the `.bak` over `binex.db`. The migrations themselves only add columns. A database written by v0.8.1 upgrades with no schema change and stays readable by v0.8.1; this is checked against a fixture written by the v0.8.1 release.

### Features

- **Eval asserts on what the agent did, not what it said** — tool calls made by `llm://` nodes are now recorded on the execution record. `ExecutionRecord.tool_calls` existed but was never filled. Each entry holds the round, name, arguments, result (cut to 2,000 characters) and an error if the call failed. New suite assert types use them:
  - `tool_called` checks a tool was called, with optional `args` (a subset match), `result_contains`, `min_calls` and `max_calls`;
  - `tool_not_called` checks a forbidden tool was not called;
  - `command` runs a shell check of the environment after the run. Exit 0 passes, with optional `stdout_contains` and `timeout_s`. The command gets `BINEX_RUN_ID` and `BINEX_WORKSPACE`.

  Suite validation errors from built-in field checks now name the field (`cases.0.asserts.1.min_calls: …`). (#155)

- **`binex eval calibrate` — measure a judge against human labels** — a YAML file holds the judge, written exactly as it is used (a node `judge:` block or a suite `type: llm_judge` assert), and items labelled `pass` / `fail` by a human in `dev` / `test` splits. The judge runs through the production code. The report has the confusion matrix, TPR, TNR and agreement with 95% Wilson intervals, coverage (`unknown` and `error` counted separately per label), and the list of disagreements with the judge's reasons. `--split dev|test|all` (default `dev`) runs one split; the test split comes with a reminder not to tune the prompt on it. The cost is estimated and confirmed before any call (`--yes` skips the prompt), and the actual spend is reported afterwards. (#152)

- **Uncertainty in eval results: Wilson intervals and `eval compare`** — `eval run` prints the pass rate of cases with a 95% Wilson interval. With `--trials`, it also prints an interval for each case and one for all trials together. In `--json` these are `pass_rate_ci`, `trials_pass_rate_ci` and `trials_passed`. `binex eval history <suite>` lists past executions with their ids. `binex eval compare <A> <B>` pairs two executions of one suite by case and runs an exact McNemar test: it lists the cases that flipped pass → fail and fail → pass, and gives the p-value. A and B can be ids, or `latest` / `previous` with `--suite`. (#153)

- **LLM judges can answer `unknown`** — a judge without enough evidence to decide used to have to guess. Both judges are now told to answer `UNKNOWN` instead: the node judge with `UNKNOWN: <what is missing>`, the eval-suite judge with `{"verdict": "unknown"}` (`{"verdict": "pass"|"fail"|"unknown"}`, where the old `{"pass": bool}` is still accepted). `unknown` is its own status. It is not a pass: it blocks the node (`assertion unknown: … [unknown] judge could not decide: …`) and fails the case. It is reported apart from rejections and errors, and `eval run` prints `Asserts: N failed, N error, N unknown`. (#154)

- **`binex eval run --trials N`** — runs every case N times, each trial a separate run with the node cache off. It reports per case the passed / failed / error / unknown trials and the pass rate, and for the suite the unbiased `pass@k` and `pass^k` for k = 1..N, with errored trials counted separately. `--min-pass-rate R` (default 1.0) sets how many trials must pass for the case to pass. `--json` gains `trials` / `pass_rate` per case and `trials`, `min_pass_rate`, `total_trials`, `error_trials`, `reliability` on the result. (#151)

- **`binex eval golden --baseline SUITE:CASE`** — a blessed eval baseline can be used as the golden run directly instead of looking up and pasting its run id; an unblessed case exits 2 naming the `bless` command that fixes it. `--json` is accepted on `golden` too (`--json-output` stays as an alias). (#138)

- **LLM-judge spend is recorded and budgeted** — judge calls were discarded after reading the verdict, so their spend appeared nowhere. Node-assertion and eval-suite judges now record each call as a cost of the run (source `judge`, task id `<node>::judge`): it is included in `total_cost` and the workflow `budget`, reported separately as `judge_cost` (`binex cost show`, `--json`, the run costs API, RunDetail, eval results), and excluded from the node's own cost, so `cost_max` still measures the node. Under a budget each judge call is checked before it is made, and concurrent judges reserve under a lock. With `policy: stop`, a call that would exceed the budget is not made: the assertion becomes an error and the run ends `over_budget`. Eval `cost_delta` compares workflow cost without judges. (#147)
- **`diff --semantic` / `bisect --semantic` report actual spend** — they used to show only the pre-flight estimate. After the run they now print the actual calls, tokens and cost (stderr), return `semantic_spend` in `--json` and in `POST /api/v1/diff` and `POST /api/v1/bisect`, and show it on the Compare and Bisect pages. An unpriced model is reported as unknown, never as free. (#147)

### Bug Fixes

- **2026-12 audit fixes (#148).** These were found in an engineering audit. Each one shipped as a defect.
  - **Eval:** a case whose run did not complete is now `fail` regardless of the baseline comparison. Cost and latency deltas are signed, so a cheaper or faster run no longer fails a `max_*` threshold. `EvalResult.total_cost` is the actual spend.
  - **Runtime:** a node coroutine that crashed used to stay `running` with no record. It is now marked failed, with an execution record and a `node:failed` event. The over-budget confirmation prompt no longer freezes every in-flight node. `eval golden` (and history bisect) no longer stops on an interactive prompt in CI.
  - **Runtime:** dynamic fan-out no longer mutates the caller's `WorkflowSpec`. Per-run state is reset between runs, and a second concurrent `run_workflow` on one `Orchestrator` is rejected instead of silently corrupting both runs. Retries now happen in one place (the dispatcher), and the cost of every attempt is recorded, including attempts discarded for an invalid output schema.
  - **LLM adapter:** only transient errors (rate limits, timeouts, connection errors, 5xx) are retried. Before, an auth error cost about 6 s and three calls before fallback. Tool-call arguments that are not valid JSON are reported back to the model instead of running the tool with `{}`. The adapter no longer prints to stdout.
  - **Replay and resume:** both now run on the orchestrator engine. Replay used to ignore `output_schema`, `when`, budgets, assertions and fan-out, and resume refused `foreach` workflows.
  - **SQLite:** schema changes are versioned migrations tracked in `PRAGMA user_version`, and real errors propagate. They used to be swallowed by `try: ALTER … except: pass`. The database is backed up before migrating.
  - **MCP server:** `run_workflow`, `diagnose_run` and `diff_runs` were broken on every call, and `diff_runs` returned an empty diff. Tool errors now carry `isError`, and `replay_node` accepts `allow_drift`.
- **litellm no longer writes to stdout.** For a model missing from its price map, litellm printed `Provider List: …` to stdout. That broke `--json` output and could corrupt `binex mcp serve`, whose stdout is the JSON-RPC channel. Every litellm import site now silences it, and a test enforces this. (#156)

- **Synchronous tools no longer freeze the run.** A plain `def` tool, including every built-in tool such as `shell_command` (up to 30 s), file I/O and `fetch_url`, used to run inside the event loop. While it ran, every other node, judge call and UI event stopped. Sync tools now run in `asyncio.to_thread`. `@tool(inline=True)` keeps a tool on the loop thread. (#166)
- **`binex run` finds `python://` tools next to the workflow.** The module was imported from the workflow's directory only under `eval run`. `binex run`, `resume`, `replay`, `start` and the Web UI did not pass that directory. Because the `binex` console script does not put the current directory on `sys.path`, a local tool module was never found, even when running from the workflow's own directory. `register_workflow_adapters` now defaults to the workflow file's directory. (#168)

- **Cost estimates now know OpenRouter prices and reasoning models.** Two problems were fixed:
  - Pre-call estimates (the judge budget check, `--semantic`) treated almost every `openrouter/*` model as unpriced, because litellm's map has only 21 of them. Prices now fall back to OpenRouter's public model list: fetched without a key, cached 24 h in `.binex/cache/`, with a stale copy used if the fetch fails, and `BINEX_PRICING_OFFLINE=1` to disable the fetch. As a result, `policy: stop` can now refuse a judge call on OpenRouter models. (#159)
  - Estimates assumed 80 (judge) or 160 (semantic) completion tokens, but reasoning models used about 3,500, roughly 10× more. Models that litellm or OpenRouter mark as reasoning are now budgeted 4,096 completion tokens, and the estimate line of `--semantic` and `eval calibrate` says "(reasoning model)". The API estimate payload and the calibrate estimate gain `reasoning`. (#158)

- **An `llm://` node with an empty model reply now fails** — when a model returned no content (`None` or whitespace), the node was marked `completed` and passed a `null` artifact to its dependents. It now fails with `model returned no content (finish_reason: …)`, and adds a hint to raise `max_tokens` when the reply was cut off by the token limit (typical of reasoning models). The call's cost is still recorded; `ChargedAdapterError` carries it to the dispatcher, which records it for every attempt. An empty streamed reply no longer triggers a second, non-streaming call. (#157)

- **Eval suite `llm_judge` no longer passes on `"pass": "false"`** — the verdict was `bool(verdict.get("pass"))`, so any non-empty string (including `"false"`) passed the case. Only a JSON boolean is a verdict now; anything else is an `error`. A reply in a Markdown code fence is accepted instead of erroring, and the judge runs at `temperature=0`. (#144)
- **Node assertion judge: an outage is no longer reported as a rejection** — an API error or unparseable reply used to produce the same `assertion failed: … judge rejected: …` as a real `FAIL`. It now blocks the node with `assertion error: … [error] judge error: <cause>`. `binex.eval.JudgeFn` returns a status (`"passed" | "failed" | "error"`) instead of a bool, and `AssertionOutcome` gains `status` (`passed` remains as a property). (#145)

- **LLM judges no longer pass output they did not read** — the node judge sent only the first 8000 characters to the model without saying so, so a problem after that point could not be caught and a `PASS` was accepted. The eval-suite `llm_judge` had no limit at all. Both now share one limit, set per assertion (`judge_max_chars:` on a node assertion, `max_chars:` on an `llm_judge` assert), then `$BINEX_JUDGE_MAX_CHARS`, then 8000. When the output is longer than the limit, a `FAIL` stands with a note saying how much was judged. A `PASS` becomes an `error`, which blocks the node or fails the case. (#146)

### Chore

- **One check engine for both eval entry points** — `eval/checks.py` holds `contains`/`not_contains`/`regex`/`equals` and the stringification for node assertions and suite asserts alike; `asserts.py`/`assertions.py` are renamed `suite_asserts.py`/`node_assertions.py`. The two YAML schemas stay distinct for now. The eval docs are merged into one page. (#119, #138)

- **CI runs mypy strict, and dependencies are locked.** mypy strict was declared but never run; it now runs in a `typecheck` job and is clean. `uv.lock` was added, and test jobs install with `uv sync --locked`. ruff and mypy are pinned. Adapters declare `supports_streaming` / `supports_progress` instead of being detected with `isinstance`. The docs were corrected: MCP tool names, test counts and the OTel coverage claim. (#148)

## v0.8.1

*2026-10-18 — semantic analysis reaches the Web UI, and Scaffold stops losing work. No behaviour changes: everything new is opt-in.*

### Features

- **UI: semantic analysis on the Compare and Bisect pages** — `diff --semantic` and `bisect --semantic` were CLI-only, because they spend the user's tokens and the CLI enforces that with an estimate and a confirmation before any call. Both pages now have a **Semantic** checkbox (off by default) that keeps the same guarantee: ticking it fetches a pre-flight estimate — calls, tokens, cost, model, the nodes that would be judged — and nothing runs until the user confirms. An unpriced model shows the cost as unknown, never as free. New endpoints `POST /api/v1/diff/estimate` and `POST /api/v1/bisect/estimate` reuse the CLI's own estimator, so the browser quotes the same number; `DiffRequest`/`BisectRequest` gain optional `semantic`/`semantic_model` (default off — existing requests behave exactly as before). The verdict JSON is now produced by one shared `verdicts_to_json`, so `diff --semantic --json` and the API cannot drift apart; its shape is unchanged. (#137)

### Bug Fixes

- **Scaffold → Open in Editor no longer discards the generated workflow** — when workflow files existed on disk, the editor's "open the first workflow when nothing is selected" rule fired as soon as the list arrived, replacing the just-generated workflow with an unrelated file and greying out Save. The editor now auto-opens a file only when it has nothing to show. The intermittently failing `test_editor_save_as_modal` E2E test was this defect, not flakiness. (#139)

### Chore

- **Release tooling** — the package version test accepts PEP 440 pre-releases (`0.8.1rc1`), which a TestPyPI dry-run needs; the publish workflow checks for its token up front and fails with a named error instead of a bare 403. (#136)

## v0.8.0

*2026-08-31 — four months of work: the debugging toolkit gets its regression half.*

Binex could already tell you what a run did. This release is about telling you what **changed** — and stopping a change from reaching main. Eval suites and `binex freeze` turn diff/bisect from post-mortem tools into a merge gate; observer mode debugs a run that never used Binex; workspace, binary artifacts and dynamic `foreach` widen what a workflow can be; resume, node caching, fallback chains and auto-repair make a long run survivable.

### Upgrade notes

- **`binex replay` can now exit 2.** If a node whose cached output the replay would reuse changed in the workflow file since the original run, the replay is refused rather than silently mixing old outputs with a new workflow. Pass `--allow-drift` to keep the old behaviour, or replay from an earlier step. (#131)
- **Eval `min_similarity` is measured differently for structured output.** It is now the fraction of unchanged leaf fields rather than a character ratio, so thresholds tuned earlier will shift — reordered keys go from 0.63 to 1.0, one changed field of ten from 0.99 to 0.9. Review suite thresholds and re-bless baselines; `docs/eval.md` has the measured table. Text output is unaffected. (#132)
- **`shell_command` now runs only an allowlist** of executables. If a workflow relied on it running arbitrary binaries, set `BINEX_SHELL_ALLOW="..."` or `BINEX_SHELL_ALLOW_ALL=1`. (#58)
- **`fetch_url` / `http_request` reject private addresses.** For local use, set `BINEX_ALLOW_PRIVATE_URLS=1`. (#59)
- **`binex bisect` is a command group** (`runs` + `history`). The bare `binex bisect <good> <bad>` form is unchanged. (#72)

### Documentation

- **Framework comparison** — a `docs/comparison.md` (and a short table in the README) covering Binex vs. LangGraph / CrewAI / AutoGen, honest about where each tool's weight sits: the others build agents, Binex debugs them. (#28)
- **Debugging & Observability guide** — a single `docs/guides/debugging.md` that walks the whole toolkit end-to-end (debug → trace → diagnose → diff/semantic → bisect → eval → cost → replay → observer), with a "which tool, when" table, so new users see the full power available. (#30)
- **Conscious Testing Boundaries** — `docs/contributing/testing.md` now states, per module, where coverage stops on purpose and why (interactive TUI paths, provider-facing branches, browser-only rendering), so a low percentage reads as a documented decision rather than an oversight. (#124)
- **Fresh-eyes documentation pass** — corrected stale test/coverage counts, clarified navigation, and added the pages that features had shipped without. (#128)
- **Eval, MCP and import guides** — `docs/eval.md`, `docs/mcp-server.md`, `docs/import.md` and `docs/dev/otel-mapping.md` for the capabilities landing in #121, plus `docs/comparisons.md`. (#121)

### Security

- **Scaffolded agent binds to loopback (#61)** — `binex scaffold agent` generated a `server.py` that ran `uvicorn.run(app, host="0.0.0.0", ...)`, exposing the new agent to the whole local network with no auth. The generated server now defaults to `127.0.0.1` and takes a `--host` flag (mirroring `binex ui`); exposing it is an explicit `--host 0.0.0.0` choice.
- **SSRF protection for `fetch_url` / `http_request` (#59)** — the HTTP tools now resolve a URL's host and reject private, loopback, link-local, reserved, multicast, and unspecified addresses (RFC 1918, `127.0.0.0/8`, `169.254.0.0/16` cloud metadata, `::1`, `fc00::/7`, `0.0.0.0`) before connecting. Redirects are followed manually and every hop is re-validated, so a public URL can't `302` into the metadata service; only `http`/`https` schemes are allowed. Opt out for local use with `BINEX_ALLOW_PRIVATE_URLS=1`. Matters on servers running `binex gateway` / `binex scheduler`.
- **`shell_command` executable allowlist (#58)** — the built-in shell tool no longer runs arbitrary binaries chosen by the model. It now permits only a conservative default allowlist (`ls`, `cat`, `grep`, `wc`, …); `rm`, `curl`, `python -c ...`, etc. are blocked unless explicitly allowed via `BINEX_SHELL_ALLOW="python3,..."` or `BINEX_SHELL_ALLOW_ALL=1`. An absolute path can't bypass the check (it matches on the basename). A prompt-injected or confused agent can no longer run destructive or exfiltrating commands by default.

### Features

- **Observer mode — CrewAI task/agent attribution (full build)** — observer mode (#73) now groups an observed CrewAI run by *task* and *agent*, not just a flat call list. Capture moved to wrapping `litellm.completion`/`acompletion` (CrewAI reassigns `litellm.callbacks` mid-run, which silently dropped the prototype's callback-based observer); attribution wraps `crewai.Agent.execute_task` so each captured call is tagged with the running `(task, agent)` via a context variable. On flush, calls become a **parent task node** (`crewai://<role>`) with per-call **child records** (`parent_task_id`), so `binex trace` shows tasks with their agent's calls nested. Task node ids are **name-based** (the synthesized "pseudo-spec"), so `binex diff` aligns two observed runs of the same crew out of the box. Everything stays guest-safe: if CrewAI is absent or its API drifted, capture still works (flat trace) with a logged warning, never a crash — and the store auto-initializes so a first-time user needs zero config. Ships with a real-CrewAI newcomer-path integration test (mocked LLM transport only), a crash-safety test, and a CI matrix (`observe-crewai`) pinning the tested CrewAI version. (#73)
- **UI: first-run guided tour** — the first time a user opens the Web UI on an empty Dashboard (no stored runs), a lightweight 5-step walkthrough (built on driver.js) spotlights the key areas in order: sidebar navigation → Editor → Scaffold → Run a workflow → inspect results. It auto-starts only for a genuine first run and remembers it's been seen (`localStorage`), so it never nags an existing user or reappears after being skipped/completed. Re-launchable anytime via **"Take the guided tour"** in the help panel. (#32)
- **Docker: CLI + Web UI in a container** — `docker/Dockerfile.webui` (multi-stage: builds the React frontend, installs Binex with it, serves the Web UI on 8420) and `docker/docker-compose.webui.yml` for `docker compose up`, with a `binex-data` volume for run/artifact/workspace persistence, API keys via env, and an optional Ollama sidecar (`--profile local`) for a fully-local stack. The image ships without `git` (the git-backed freeze/bisect/provenance features degrade gracefully to a no-op, and a container run has no repo to capture); the Dockerfile documents the one-line add for using them against a mounted repo. Distinct from the existing `docker/docker-compose.yml` (the A2A agent-server mesh). (#33)
- **UI: "Files changed" per node in the debug view** — for a run with a [workspace](#), each node's detail now lists the files it changed in the shared git workspace (#75). A new `GET /runs/{id}/files-changed` reconstructs the per-node file diffs from the workspace repo after the fact (reading each `node: <id>` commit's changed files, since the in-memory node→commit map is gone once the run ends). Runs without a workspace simply show nothing. (#75)
- **UI: binary-artifact thumbnails in the lineage graph** — the lineage API now flags binary nodes (`binary`/`mime`/`blob_url`) and the lineage graph renders an inline **image thumbnail** on image artifacts (with a mime tag), instead of a JSON-envelope preview. Selecting one shows the full-size image, an audio player, or a download link in the detail panel. Reuses the blob-serving endpoint (#76). (#76)
- **UI: `×N runtime` badge on `foreach` nodes** — the visual editor now parses a node's `foreach` field and shows an amber `×N runtime` badge on it, so dynamic fan-out (#77) is visible *before* the run expands it (one node with the badge, not N unknown workers). Ordinary nodes are unaffected. (#77)
- **UI: Replay button for observed-run calls** — in the debug view of an `observed` run (#73), each captured LLM call's Replay button now opens a **single-call replay** dialog: swap the model and/or edit the prompt, re-send, and see the original vs. new response **side by side** with a changed/identical badge, the replay cost (flagged as experimentation), and any requested-but-not-executed tool calls. Powered by the merged `POST /runs/{id}/calls/{call_id}/replay` endpoint (#74). Non-observed runs keep the existing from-step node replay. (#74)
- **UI: inline previews for binary artifacts in the debug view** — building on the binary-artifact backend, the debug report now flags binary output artifacts (`binary`/`mime`/`size`/`blob_url`; the envelope is kept intact, not stringified) and the debug view renders an **inline preview** when one is expanded: `<img>` for images, an `<audio>` player, an inline PDF, or a download link otherwise — with a mime badge on the row. Detection is robust (the flag *or* the envelope's `kind`) and degrades gracefully when a payload URL is absent. (#76)
- **UI backend: binary previews & per-call replay endpoints** — the Web UI API can now serve binary artifacts and drive single-call replay. `GET /runs/{id}/artifacts` flags binary artifacts (`binary: true`, `mime`, `size`, `blob_url`) and a new `GET /runs/{id}/artifacts/{artifact_id}/blob` streams the raw payload with its correct `Content-Type` — the foundation for inline image/audio/PDF previews and lineage thumbnails (#76). `POST /runs/{id}/calls/{call_id}/replay` re-runs one captured LLM call (optional `model`/`prompt`/`mock_response`) and returns the original-vs-replay comparison — the foundation for the observed-run "Replay" button (#74/#73). Backend only; the React components consume these next. (#76, #74)
- **Stateless single-call replay of observed runs** — because observer mode (#73) captures each call's *complete* request (messages, model), any one call from an observed run can be replayed statelessly — all of the framework's memory/context is already baked into the captured messages, so nothing needs reconstructing. `binex replay <run-id> --call <call-id> [--model X] [--prompt-file F]` re-sends the call (optionally with a swapped model or edited prompt) and shows the original vs. new response side by side — the dominant iteration loop ("this agent answered badly → try another prompt/model on the same input") without touching the user's codebase. Deliberately bounded: replay **stops at tool use** (a requested tool call is displayed with its arguments but never executed), there is **no downstream continuation** (the result is a comparison artifact, not fed back into the pipeline), and the replay's cost is recorded as `source: replay` and **excluded from run-level cost aggregation** (shown as experimentation spend). `--mock-response` allows fully offline verification (pairs with `binex observe-demo`). (#74)
- **Observer mode (prototype) — debug an existing CrewAI run without migrating it** — the `crewai://` adapter asks users to move their Crew *inside* a Binex workflow, and even then it runs as one opaque node. Observer mode watches an existing run in place — two lines in the user's own code: `with observe("my-run"): crew.kickoff()`. Interception is at the **LiteLLM** layer (a custom callback), so it captures the full raw request (messages, model, params) and response of every call with exact token/cost accounting — which is also what makes single-call replay (#74) possible. The observed run lands in the normal `.binex` store (per-call records, costs, response artifacts), marked `observed` and shown as such in `binex debug`, so opaque LLM spend becomes a local, private per-call cost breakdown. As a guest in someone else's process, `observe()` **never crashes the user's run** — every internal error is swallowed to a log warning. This is the validation-gate prototype for #73; per-agent/task attribution and the replay UI build on top once the approach is validated. Includes `binex observe-demo` — a fully offline (LiteLLM `mock_response`, no API key) simulated multi-agent run that exercises the real capture path so the trace + per-call cost breakdown can be verified without a real Crew. (#73)
- **Binary artifacts — images, audio, PDFs as first-class node outputs** — the artifact store was JSON-only, so an image generator, TTS, or PDF renderer had no native way to emit its result into the DAG. An artifact is now a JSON envelope plus, for binaries, a **content-addressed payload**: the envelope `{kind: "binary", mime, size, sha256, path}` is the artifact's `content` (JSON artifacts unchanged — fully backward compatible), and the bytes live at `.binex/artifacts/blobs/<sha256>`. Content addressing gives **free deduplication** (an asset flowing through five nodes is stored once) and a ready-made cache key — node caching (#68) already hashes artifact content, so the sha in the envelope is picked up for free. Binaries feed into LLM nodes **routed by mime type**: `image/*` into a vision-capable model as a real image message (LiteLLM multimodal), while a model without vision (or audio/video) gets a textual descriptor plus the file so the agent can pass it onward without "seeing" it — a runtime warning flags the downgrade. `binex clean blobs` garbage-collects blobs no run references (with `--dry-run`). Size-limited (100MB) with no transcoding or image-diffing in v1; a blob-serving UI (previews, lineage thumbnails) and a native `media://` adapter are deferred follow-ups. (#76)
- **Workspace — a shared, git-snapshotted filesystem for multi-agent runs** — many workflows are agents collaborating on an *accumulating body of files* (a coder writes `src/`, an asset agent fills `assets/`, a tester runs the build), which pipe-passed artifacts can't model. A run can now declare a `workspace` (empty, copied from a local dir, or a git clone); it lives at `.binex/workspaces/<run_id>/` and **is itself a git repository**. After each write node an automatic commit tagged `node: <id>` gives, for free: per-node file diffs (`files_changed`), file-level lineage, rollback, and **restore points** so replay/resume work for file-based flows. LLM nodes get `read_file`/`write_file`/`list_files` tools **jailed to the workspace root** — absolute paths, `..`, and symlink escapes are all rejected (critical alongside `shell_command`, #58); `local://`/`python://` handlers receive the root via `task.config["_workspace_root"]`. Concurrency is correct-by-construction: nodes declare `workspace: read` or `workspace: write`, and an async readers-writer lock serializes writers while readers parallelize. Pipe-passed JSON artifacts remain the mechanism for small structured data — the two coexist. Workspaces are heavy, so `binex clean workspaces [--older-than N] [--dry-run]` reclaims them. v1 defers per-node worktree merge, and debug/diff surfaces land in a follow-up. (#75)
- **Dynamic fan-out — runtime `foreach` nodes** — `scatter` fixes N at load time; real workloads decide N at runtime (a planner picks the subtasks, a lister finds 600 episodes). A node with `foreach: <mapper>` stays a single placeholder in the static DAG and, when the mapper emits its array, **expands at runtime** into one worker per item plus an aggregator — the scheduler stays static ("more nodes appeared"), reusing the same DAG-mutation path rather than a dynamic scheduler. Guardrails are mandatory and up-front: a `max_items` cap (default 100) and a pre-expansion **budget estimate** stop a mapper that returns 10 000 items (by bug or prompt injection) *before* any worker runs. `on_item_failure: continue` (default) hands the aggregator the successes plus a failure list without failing the run; `fail_fast` blocks. Each item is keyed by content hash (or an explicit `item_key` JSONPath) rather than list index, so node cache (#68) and cross-run diff still match "episode 42" when the list shifts. Downstream nodes that depended on the foreach node are transparently rewired to its aggregator. v1 is single-level (no nested foreach) and non-streaming. (#77)
- **Semantic diff (`binex diff --semantic`)** — tells "reworded the same answer" from "the answer actually changed", instead of drowning you in textual noise. For each node whose content differs, a cheap model answers **narrow, targeted questions** — did the JSON structure change? did factual claims change? did only tone/format change? — at **temperature 0** with a per-question confidence, so verdicts are stable and auditable. Structure/facts changes are flagged meaningful (⚠); tone/format-only changes collapse as cosmetic; a judge error or unparseable reply fails safe (conservatively "changed", never silently collapsed). This is the first feature where Binex spends *your* tokens, so it is strictly opt-in and cost-transparent: nothing runs without `--semantic`, and it prints a token/dollar **estimate and asks for confirmation before any call** (`--yes` to skip). `--semantic-model` is configurable and works fully local via Ollama (shown as free). `--json` adds a `semantic` array. Raises the signal quality of `binex diff`, `bisect`, and `eval`, which all consume diff verdicts. (#71)
- **`binex bisect history` — find the commit that broke pipeline quality** — a `git bisect run` for agent workflows. Given a good and a bad commit (or run ID, resolved to its recorded commit), it binary-searches the ancestry path, re-running the workflow *as it existed at each probe commit* and judging pass/fail with the eval criterion (#60: the workflow's own assertions, plus an optional `--baseline` diff with `--min-similarity`/`--max-*-delta`). Each probe runs in an isolated **git worktree**, so the working tree and `HEAD` are never touched; a commit whose workflow file is missing or can't be evaluated is **skipped**, never falsely blamed. Reports the first bad commit and hands off to the node-level bisect to find the offending node within it. Node caching (#68) keeps it affordable. `binex bisect` is now a group (`runs` + `history`); the bare `binex bisect <good> <bad>` form is unchanged. (#72)
- **Git provenance in run metadata** — every run now records the commit it executed at (`git_sha`) and whether the working tree was dirty (`git_dirty`), captured best-effort from the workflow's repo (missing git / non-repo / errors are silent — no run ever fails over this). Surfaced in `binex debug` (`Commit: <sha> (dirty)`) and its `--json`. This is the cheap, ship-now half of history bisect (#72): it maps runs to commits so a future `binex bisect history` can binary-search the commit that broke pipeline quality. (#72)
- **Workflow eval & regression testing** — turn diff/bisect from a post-mortem tool into a pre-merge safety net. Nodes can declare block-on **assertions** in YAML (`contains`/`lacks`/`matches`/`equals`/`min_length`/`max_length` on output, `cost_max`/`latency_max_ms` on metrics, and an LLM-as-judge `judge` rubric); a failed assertion fails the node — and its dependents — on every run, not just during eval. The new `binex eval <workflow>` command runs the workflow and exits non-zero on any assertion/node failure, and with `--baseline <run-id>` diffs the fresh run against a stored "golden" run using the existing diff engine, failing on divergence beyond `--min-similarity` / `--max-latency-delta-ms` / `--max-cost-delta` (a node status change always diverges). Judge calls and unparseable judge replies **fail closed** so a broken judge can't green-light a regression. Ships with a GitHub Actions recipe for running evals on PRs that touch workflow YAML or prompts. Foundation for `binex bisect` (#72). (#60)
- **`binex freeze` — pipeline lockfile & drift detection** — writes a `binex.lock` (a package-lock.json for a pipeline): per node, the agent, resolved model, and content hashes of the prompt, parameters, and tools. `binex freeze --check` and `binex run --frozen` report exactly what drifted since the lock — half the answer to "why did yesterday's run behave differently", before any debugging. The lock is honest about pinnability: `gpt-4o` and other bare aliases are marked `pinned: false` (the provider changes them underneath), while dated snapshots (`gpt-4o-2024-11-20`) and digests are `pinned: true`. (#69)
- **Generalized cost tracking** — cost is no longer assumed to be token-based. A `local://`/`python://` handler that accepts a `report_cost` parameter can declare its own cost — `report_cost(seconds=7200, unit_price=0.0001)`, `report_cost(characters=5000, unit_price=...)`, `report_cost(requests=1, unit_price=...)`, or an explicit `report_cost(cost=...)`. Records gain `unit` (`tokens`/`seconds`/`characters`/`requests`/`custom`), `quantity`, `unit_price`, and `provenance` (`litellm`/`declared`/`manual`); existing token records default to `tokens`/`litellm` (backward compatible, with a sqlite migration). Aggregations, the cost dashboard, and budgets consume the generalized records transparently, and `binex cost simulate` leaves non-token costs unchanged across model swaps. (#79)
- **Progress protocol & heartbeat timeouts** — long-running non-LLM nodes (Whisper, rendering, training) can report progress so they're visibly alive instead of being killed by the default deadline. A `local://`/`python://` handler that accepts a `report_progress` parameter calls `report_progress(fraction, message)`; subprocess/`a2a://` agents use the binex-trace SDK's new `trace.progress(...)`. Progress surfaces as a `node:progress` runtime event (per-node UI progress) and a trace event. A new `heartbeat_timeout_ms` node field applies the timeout to **silence** rather than total duration — a node that keeps reporting stays alive, while `deadline_ms` remains an optional hard cap. (#78)
- **Repair escalation** — combines auto-repair (#65) with fallback chains (#66). With `repair: { escalate: true }` and a fallback chain, a node whose schema repair is exhausted promotes to the next model and retries the repair ladder there (trace event `escalated: schema_repair_exhausted`, distinct from transport-error fallback). This turns the two reliability features into an automatic cost optimizer — route everything through a cheap model, let the strong model catch only the hard tail. `--no-fallback` disables escalation too. (#67)
- **Model fallback chains** — a node can list `fallbacks: [model2, model3]`; when the primary model fails on an infrastructure error (rate limit `429`, `5xx`, timeout, model-not-found, or auth `401` with a loud warning), Binex moves to the next model instead of failing the whole run. It never falls back on a model that answered but poorly (that's auto-repair). For reproducibility — silent model swaps would corrupt diff/bisect/eval — each execution records `requested_model` and `actual_model`, the swap is stored on `artifact.metadata.fallbacks`, and `binex run --no-fallback` (or `BINEX_NO_FALLBACK=1`) disables the chain for clean benchmarks. `binex validate` warns when a fallback has a smaller context window than the primary or lacks function-calling while the node declares tools. (#66)
- **Node caching** — reuse a node's result when nothing that affects its output has changed, so editing a downstream prompt no longer forces re-running (and re-paying for) unchanged upstream nodes. The cache key is a content hash of the agent, resolved prompt, model parameters, tools, and input-artifact content; a hit is served at `$0` with a distinct `node:cache_hit` trace event pointing to the source run. Opt-in via per-node `cache: true` or run-level `binex run --cache`; `binex run --offline` runs only from cache (a miss fails the node — VCR-style iteration). New `binex clean cache [--older-than DAYS] [--dry-run]` clears the cache. (#68)
- **Auto-repair for structured output** — instead of failing (or blindly re-running) a node whose output doesn't match its `output_schema`, Binex now repairs it via a cheapest-first ladder: (1) **deterministic repair**, always on and zero-token — strips markdown fences, extracts the first balanced JSON value, drops trailing commas, and replaces the artifact content with clean JSON for downstream nodes (works for every agent type); (2) **native structured output** — `llm://` nodes whose model supports it get the schema passed into the completion call (`response_format`), detected per-model; (3) **feedback loop** — `repair: { max_attempts: N }` re-asks the model in-context with the validation errors, up to N times (`local://`/`a2a://` stay fail-fast). Repair tokens are counted in run cost; the artifact records `metadata.repair_attempts` and which step succeeded. (#65)

- **Event-driven scheduler** — the orchestrator now dispatches each node as soon as its dependencies complete, waking on the first completion (`asyncio.wait(FIRST_COMPLETED)`) instead of awaiting a whole batch. A slow node no longer blocks nodes whose dependencies already finished, and the busy-wait polling loop is gone. Combined with the concurrency cap, wide DAGs are both faster and safe. (#56)
- **Concurrency cap** — the orchestrator no longer dispatches unlimited nodes at once. A `concurrency` workflow field caps in-flight node execution, as a global scalar (`concurrency: 8`) or a per-provider mapping (`concurrency: {default: 8, openai: 5, ollama: 1}`). Providers are derived from the agent URI; a node holds a global slot plus its provider slot (acquired global-first, so no deadlock). Configurable via the `BINEX_MAX_CONCURRENCY` env var (default `8`); the workflow field takes precedence. Prevents wide fan-out (e.g. `scatter` with N=50) from tripping provider rate limits. (#55)
- **`binex resume <run-id>`** — continue a failed or interrupted run from where it stopped. Completed nodes are cached (artifacts reused, budget not re-spent); failed, timed-out, pending, and orphaned-running nodes are re-executed. The resumed run is a new immutable child linked via `resumed_from`. Partitioning is by node status (not a topological prefix), so parallel-branch failures resume correctly. Per-node drift detection re-runs only nodes whose definition changed; a topology change is refused unless `--force`. `cancelled`/`stopped` runs resume with a warning; `running` runs are refused without `--force` to avoid double execution. `--from <node>` forces re-execution from a node and its descendants. Budget is cumulative across the resume chain. (#54)
- **`binex cost simulate`** — estimate what a run would cost on a different model from its stored token counts and litellm pricing, with **zero LLM calls**. `--node NODE --model M` swaps one node; `--all-nodes M` re-prices the whole pipeline. Results are shown as a range, not a point: the swapped node gets a ±10% tokenizer band, nodes downstream of the swap get a wider band (a different model may change output length, cascading into downstream inputs), and unpriced models keep the original cost and are flagged. `--json` for machine-readable output. (#70)
- **Eval suites, MCP server, and OTel trace import** — three capabilities landing together. **Eval suites** promote the single-workflow eval (#60) to a declarative suite: a `suite.yaml` lists cases with their inputs, assertions, and thresholds, `binex eval run` executes them (`--parallel N`), `binex eval bless` records a run as the case's baseline, and `binex eval baselines` lists what is blessed; `--format github` emits `::error`/`::warning` annotations and `--strict-baseline` turns a missing baseline into a failure, so a suite is a merge gate rather than a report. The original single-workflow form lives on as `binex eval golden`. **MCP server** — `binex mcp serve` exposes ten tools over stdio (list/run workflows, run status, debug a node, diagnose, diff, replay a node, run an eval suite, fetch an artifact), so an AI client can drive and inspect Binex without leaving the chat; register with `claude mcp add binex -- binex mcp serve`. **OTel import** — `binex import otel <file.json>` converts an OTLP/JSON trace into a Binex run, and `binex collect` runs a live collector endpoint that finalises a trace on its root span plus a quiet period; OpenInference (`llm.*`) attributes take precedence over OpenLLMetry (`gen_ai.*`). Imported runs are marked `source="otel-import"` and are read-only for replay/bisect — `ensure_replayable()` is the single gate enforcing that across CLI (exit 2), REST (422) and MCP. Also adds `ScriptedInputAdapter`, which answers `human://` nodes from preset values so a workflow with a human step can run non-interactively in an eval. (#121)
- **`binex bisect --semantic` and a dependency-order walk** — on prose the similarity ratio is not a weak signal, it is the wrong one: rewording scores ~0.44 and gets flagged, while inserting a "not" scores ~0.98 and passes. With `--semantic` a temperature-0 judge decides every text node whose output differs at all, using the same narrow rubric as `diff --semantic`; only *structure* and *facts* count as a divergence, `--threshold` stops deciding text nodes, and structured content never reaches the judge because the field-wise comparison already answers exactly and for free. The walk stops at the first meaningful divergence — later nodes are consequences, not causes — and a judge that cannot be reached falls back to the threshold rather than silently turning every node into a match. Cost is estimated and confirmed before any call, on stderr so `--json` stays parseable. Separately, nodes are now walked in **dependency order**, recovered from the artifact references in the execution records (no workflow file needed, so imported runs work too), with ties broken on node id: previously the walk followed store order, so on a fan-out which sibling was blamed as the root cause depended on which branch happened to finish first. (#133)

### Bug Fixes

- **SQLite WAL mode** — the store now opens the database with `PRAGMA journal_mode=WAL` (plus `busy_timeout=5000` and `synchronous=NORMAL`). The Web UI can read run data while the orchestrator is actively writing execution/cost records, instead of hitting `database is locked` during live runs. (#57)
- **Replay no longer reuses stale cached upstream silently** — `binex replay --from X` reuses every node before `X` verbatim, so if one of those definitions changed in the workflow file since the original run, the replay quietly mixed old outputs with a new workflow. `resume` already checked for this; replay did not. A drift gate now compares each cached node against the original run's workflow snapshot and refuses with `WorkflowDriftError`, naming the drifted nodes — CLI exits 2 with `--allow-drift` as the escape hatch, REST returns 409 `workflow_drift`, MCP returns `code="workflow_drift"`. Replay also stores its own snapshot, so a replay run is drift-checkable in turn. The comparison excludes input keys bound from `${user.*}`: a snapshot holds the substituted value while the file holds the template, and comparing them flagged every `--var` run as drifted — which was **also live in `resume`**, where it silently re-executed (and re-paid for) every node of any parameterised workflow. Also fixes a three-way drift in the built-in agent prefix list: `cao` was dispatched but never reserved, so a plugin could claim `cao://`, pass conflict validation, and then be silently shadowed. (#131)
- **Structured artifact content is compared by field, not as `str(dict)`** — `Artifact.content` is usually a mapping, but the comparison path stringified it and scored the result with `difflib`. A character ratio measures how many characters moved, which on structured data is anti-correlated with meaning because the changes that matter most are the smallest: reordered keys scored 0.636 and were flagged as the divergence, while `"approved"` → `"rejected"` scored 0.915 and passed as a match, and a changed number beside a long text field scored 0.999. No threshold separates those. Mappings and lists are now compared field by field — similarity is the fraction of unchanged leaf paths, so key order is irrelevant — and `diff`, `bisect` and the Web UI name the field that moved (`decision: 'approved' -> 'rejected'`) instead of printing a ratio. Text content keeps the character ratio; that is what `--semantic` is for. **Note for eval users:** `min_similarity` reads the same value, so thresholds tuned against the old numbers will shift — one changed field in a ten-field object now scores 0.9 instead of 0.9858. See `docs/eval.md` for the measured before/after table. (#132)
- **`last_n` in the export endpoint** — `GET /api/v1/export` accepted the parameter but ignored it, always exporting every run. (#114)
- **Pinned `mcp<2`** — `mcp` 2.0.0 removed `mcp.server.fastmcp`, which `binex mcp serve` imports; an unpinned install broke the MCP server on first use. (#129)

### Chore

- **E2E suite migrated to pytest** — the Playwright tests were standalone scripts; they are now a pytest suite with Page Object Model, failure artifacts (screenshot/video/trace), parallel execution and a CI job. Selectors live only in page objects, page objects expose actions and locators but never assertions, and finite sets (sidebar links, export formats) are enums rather than strings. (#113, #117, #126)
- **`tests/unit` split into per-layer packages** — one flat directory became `models/`, `stores/`, `adapters/`, `runtime/`, `graph/`, `cli/`, `gateway/`, `workflow_spec/`, `ui_api/`, `tools/`, `telemetry/`, `trace/`, `agents/`, `scheduler/`, `eval/`, `qa/`, mirroring `src/binex/`. (#115)
- **Web UI API coverage** — the tools, system, scheduler, gateway, CAO, MCP-wiring, SSE-events, export and replay routers gained tests; several were previously untested end to end. (#116, #118, #120, #122, #123, #125)
- **Coverage gate and nightly sweep** — a `coverage` workflow fails under 80% (measured 84%), `tests/` is linted alongside `src/`, and a nightly job runs the full suite on 3.11/3.12/3.13 plus the browser E2E, so dependency drift surfaces without waiting for a PR. (#127)
- **Frontend tests run in CI** — `ui/` had 175 vitest tests that were never executed by any workflow, and as a result a broken `reactflow` mock had been failing on `master` unnoticed. A `frontend` job now runs `npm ci`, `tsc --noEmit` and `vitest run` on Node 20; the mock was rebuilt as a partial mock (`importOriginal`) so it cannot rot the same way again. (#130, #103)

## v0.7.5

Amber redesign, pattern step editor, and repository polish.

### Features

- **Amber UI redesign** — full palette audit across editor, dashboard, and landing page. Amber primary token, sharp corners, JetBrains Mono typography, dark #0b0b0c base.
- **Pattern Step Editor** — per-step model, prompt, and `max_retries` overrides in the visual editor. Collapsible step rows with model inheritance display.
- **Per-step retry policy** — `max_retries` in YAML `steps:` block applies `RetryPolicy` with exponential backoff to individual pattern sub-nodes at runtime.
- **Built-in prompts** — 20 prompt templates for all 9 pattern types (`.md` files in prompt library + "Default" button in step editor).
- **Docs theme** — MkDocs documentation restyled to match landing page: amber accent, dark background, JetBrains Mono, no light mode.

### Bug Fixes

- **Dropdown clipping** — fixed `CollapsibleSection` `overflow-hidden` blocking ModelSelect dropdown in node editor.
- **Landing page links** — replaced all placeholder `href="#"` with real GitHub/docs URLs.
- **E2E navigation test** — updated sidebar collapse/active-link assertions for inline-style sidebar (no Tailwind classes).

### Chore

- Removed internal dev files from repo root: `SCAN_RESULTS.md`, `improvement_log.md`, `program.md`, `program_propose.md`, VHS tape scripts.

## v0.7.0

Pattern Nodes release — macro-node patterns that expand into full sub-DAG pipelines.

### Features

- **Pattern Nodes** — 9 built-in patterns: `critic`, `debate`, `best_of_n`, `reflexion`, `scatter`, `fsm`, `constitutional`, `chain_of_verification`, `plan_execute`. Each expands into a wired sub-DAG at runtime.
- **PatternExpander** — `expand_patterns()` resolves pattern nodes in a `WorkflowSpec` before execution. Handles nested pattern chains, back-edges (loops), and external `depends_on` wiring.
- **YAML integration** — patterns declared inline via `pattern:` field on any node; `config.steps` for per-step model/prompt overrides.
- **UI: Node Palette** — 9 pattern types in the DAG editor palette with icons and descriptions.
- **UI: Pattern Group** — collapsed sub-DAG view in the graph editor with expandable detail.
- **UI: Pattern Config** — per-step model, prompt, and config overrides in the sidebar.
- **Workflow cookbook** — example YAML workflows for all 9 patterns in `docs/`.

### Bug Fixes

- **Pattern expander** — fixed critical bug where cross-pattern `depends_on` was not rewired for expanded nodes (chained patterns produced stale pattern IDs).
- **`has_rich()`** — added `sys.stdout.isatty()` check to prevent Rich hanging in non-TTY environments (CI, CliRunner).
- **CI stability** — added `pytest-timeout` (30s per test) to prevent hanging tests from blocking CI indefinitely.

## v0.6.5

Security, Performance & Observability release.

### Security (CRITICAL)

- **shell_command** — patched command injection: replaced `shell=True` with `shell=False` + `shlex.split()`. Shell metacharacters no longer interpreted.
- **calculator** — patched arbitrary code execution: replaced raw `eval()` with AST whitelist validation. Only math expressions and whitelisted functions permitted.

### Features

- **binex-trace SDK** — lightweight A2A agent tracing via structured JSON on stderr. API: `trace.task()`, `trace.log()`, `trace.checkpoint()`. Zero runtime dependencies.
- **Trace events storage** — trace events persisted in SQLite alongside execution records
- **`binex trace subtasks`** — new CLI command to render subtask tree from captured stderr
- **`binex trace node --node`** — show trace events in node detail view

### Performance

- **Cost dashboard** — batch SELECT + SQL aggregation replacing N+1 queries
- **CAO sessions** — batch UPDATE for session status changes

### Documentation

- **Trace SDK guide** — `docs/features/trace-sdk.md`
- **Security model** — `docs/features/security.md`

## v0.6.4

Type Safety & Performance release.

### Features

- **Mypy strict type annotations** — full typing added to all modules (cli, ui, runtime, trace, agents, tools, models, stores)
- **Query pagination** — `limit` and `offset` parameters on `list_runs()` for large dataset handling
- **Scheduler documentation** — new `docs/cli/scheduler.md` with CLI commands, YAML config, and examples
- **Tools & MCP documentation** — new `docs/features/tools-mcp.md` covering built-in tools, MCP servers, and security

### Fixes

- **SQLite column order** — replaced `SELECT *` with explicit column list to fix migration-induced column order mismatch
- **Diff page inline display** — artifact diffs now render inline under the table row instead of at the bottom of the page
- **5 real type mismatches** caught and corrected by mypy strict checking
- **71 ruff lint errors** fixed (I001 import sorting, E501 line length, F401 unused imports)
- **Exception logging** — swallowed exceptions now logged in observability module
- **Budget checks** — made non-blocking for Web UI responsiveness
- **Artifact access safety** — guard against empty artifact lists in runtime dispatcher

### Performance

- **SQLite indexes** — added on `cao_sessions.status` and `run_id` for execution/cost records
- **Cost calculation** — new `get_node_cost()` to avoid loading all cost records during budget checks
- **Replay artifacts** — batch-fetch to eliminate N+1 queries
- **BFS scheduler** — `deque.popleft()` instead of `list.pop(0)` for O(1)
- **HTTP client** — reuse `httpx.AsyncClient` in A2A adapters and health checker

## v0.6.3

Logo & Landing redesign release.

### Features

- **Logo redesign** — "Binary Flow" mark from binary tree DAG paths, purple→cyan gradient, new favicon
- **Landing page redesign** — "Electric Minimalism with Cinematic Motion" — asymmetrical hero, staggered features grid, Syne + Inter fonts, entrance animations
- **Blog plugin** — mkdocs-blog integration with first post

### Fixes

- Human workflows — pre-create run record to prevent live page 404
- Blog post improvements — content clarity, CTA, og:image

## v0.6.2

Web UI Tools & Scheduler release.

### Features

- **Built-in Tools** — 10 built-in tools: calculator, dice_roll, fetch_url, http_request, web_search, read_file, write_file, shell_command, json_parse, random_choice
- **MCP Server Integration** — Model Context Protocol support via stdio and HTTP/SSE transports
- **Tools in Web UI Editor** — tool picker, MCP config panel, collapsible sections for LLM nodes
- **Scheduler Cron** — `schedule` field for cron expressions; `binex scheduler start/list/add/remove` CLI commands
- **Cost Dashboard** — `/costs` page with KPI cards, trend chart, cost breakdown, budget status

### Fixes

- Cost dashboard route and diff page combobox selectors
- Select component option handling in E2E tests

## v0.6.1

PyPI compatibility release.

### Fixes

- README images converted to absolute GitHub URLs for PyPI display

## v0.6.0

Web UI Enhancement release.

### Features

- **Scaffold redesign** — template cards with categories, MiniGraph SVG preview, node count badges; 4→5 categories (new: Agentic Patterns)
- **3 new agentic patterns** — reflection, plan-execute-verify, dry-run-harness (20 scaffold templates total)
- **8 workflow prompts** — planner, analyzer, executor, task decomposer, and more for DAG-native roles (119 prompts total)
- **Prompt Library** — new Build page with search, category tabs, markdown preview, "Use in Editor" integration; custom prompt creation with built-in deletion protection
- **Model Selector v2** — provider-aware selection via `GET /api/v1/providers`, searchable Command popover, tier badges, configured vs unconfigured providers, recently used models
- **`binex list`** — discover available workflows in current directory and examples (`--json` supported)
- **`binex start` consolidation** — `binex init` now alias for `binex start`; added `--quick` flag for non-interactive setup
- **README refresh** — inline screenshots, 3-panel GIF demo, quickstart callouts
- **Landing page** — project website with feature overview

### Fixes

- Editor visual mode sync — YAML↔canvas changes now propagate correctly
- HelpPanel z-index overlap with editor sidebar resolved
- Scaffold prompt inlining — generated YAML now includes system_prompt content instead of placeholder text

### Notes

- `__version__` synced with pyproject.toml (was 0.4.0, now 0.6.0)
- New API endpoint: `GET /api/v1/providers` for model selector
- Scaffold API now includes `category`, `description`, `use_case`, `node_count` fields

## v0.4.0

Observability & Persistence release.

### Features

- **OpenTelemetry integration** — optional run-level and node-level tracing spans (`binex.run`, `binex.node.<id>`), zero overhead when disabled (no-op fallback)
- **Workflow schema versioning** — `version` field on workflows (default 1), migration framework for future schema changes
- **Workflow snapshots** — every `binex run` stores an immutable SHA256-deduplicated snapshot of the workflow definition in SQLite
- **`binex workflow version <file>`** — display the schema version of a workflow file
- **`binex workflow diff <run1> <run2>`** — compare workflow definitions used in two different runs (unified diff)
- **CSV/JSON export** — `binex export <run-id>` for run data export (`--format json`, `--last N`, `--include-artifacts`)
- **Webhook notifications** — run lifecycle events (completed, failed, budget exceeded) sent to configured webhook URLs

### Installation

```bash
pip install binex[telemetry]   # OpenTelemetry tracing (optional)
```

### Notes

- Existing workflows without a `version` field default to version 1 (backward compatible)
- `workflow_snapshots` SQLite table and `workflow_hash` column added via lazy migration
- OTEL tracing activates only when `opentelemetry` is installed AND `OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_TRACES_EXPORTER` is set

## v0.3.0

Framework Adapters release.

### Features

- A2A Gateway — standalone proxy with routing, auth, fallback, health checking
- LangChain adapter — run LangChain chains as workflow nodes
- CrewAI adapter — integrate CrewAI crews via A2A protocol
- AutoGen adapter — bridge AutoGen agents into Binex pipelines
- Plugin system for custom adapters via entry points

## v0.2.0

Developer Experience release.

### Features

- `binex diagnose <run-id>` — automated root-cause analysis for failed runs
- `binex bisect <run-id>` — binary search for regression-introducing node
- Streaming output for long-running LLM nodes
- Improved `binex diff` with side-by-side artifact comparison
- Node output schema validation (`output_schema` in YAML)

## v0.1.0

First public release.

### Features

- DAG-based workflow runtime with topological scheduling
- Artifact lineage tracking across pipeline steps
- Replayable workflows with agent swap support
- Run diffing for side-by-side comparison
- CLI interface: run, debug, trace, replay, diff, artifacts, explore, scaffold, validate, doctor
- Agent adapters: LLM (via LiteLLM), local Python, A2A protocol, human-in-the-loop
- Human approval gates with conditional branching
- 9 LLM providers out of the box (OpenAI, Anthropic, Gemini, Ollama, OpenRouter, Groq, Mistral, DeepSeek, Together)
- Rich colored output (optional)
- SQLite execution store + filesystem artifact store
- Interactive project initialization wizard
- DSL shorthand for workflow generation
- MkDocs documentation site
