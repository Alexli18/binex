# Eval — Regression Testing for Agent Pipelines

Binex lets you **prevent** regressions, not just diagnose them. There are two ways in, and they are for different jobs.

## Which one do I want?

| | **Node assertions** | **Eval suites** |
|---|---|---|
| Written in | the workflow YAML, per node | a separate `suite.yaml`, per case |
| Enforced | on **every run** — a failed assertion fails the node | only when you run the suite |
| Reference run | `binex eval golden --baseline` | `binex eval bless` |
| Use it for | invariants that must always hold ("never emits an apology") | a matrix of inputs graded against known-good outputs |
| Command | [`binex eval golden`](#node-assertions) | [`binex eval run`](#eval-suites) |

They are not alternatives — a workflow with node assertions can also be driven by a suite, and the suite inherits the assertion failures.

!!! note "The same check means the same thing in both"
    `contains`, `regex` and the LLM judge share one implementation, and artifact content is rendered the same way for both: **JSON** for mappings and lists. Before 2026-08 the two used `json.dumps` and Python's `str()` respectively, so for `{"decision": "approved"}` a `contains: '"decision"'` passed in a suite and failed as a node assertion, and `contains: "'decision'"` did the opposite. Node assertions written against the single-quoted form need updating to double quotes.

A blessed baseline and a golden run are the same thing — one stored reference run. `binex eval golden --baseline SUITE:CASE` uses a baseline blessed with `binex eval bless`, and `binex eval bless --run <id>` blesses any run.

## Eval suites

`binex eval` lets you define declarative test suites that run your workflows, compare outputs against blessed baselines, and produce CI-friendly verdicts. No API keys required for local workflows.

## Quick Start

```bash
# 1. Run the bundled example suite (local:// agents only)
binex eval run examples/eval/research-eval.yaml
# → all cases report "no_baseline" (asserts still checked), exit 0

# 2. Bless the latest runs as baselines
binex eval bless examples/eval/research-eval.yaml

# 3. Re-run — now compared against baselines
binex eval run examples/eval/research-eval.yaml
# → PASS table, exit 0

# 4. Break the workflow, re-run
binex eval run examples/eval/research-eval.yaml
# → FAIL: min_similarity violated, exit 1
```

## Suite YAML Reference

```yaml
name: my-pipeline-eval        # required — baseline/result key
workflow: workflow.yaml        # required — resolved relative to suite file

thresholds:                    # optional suite-level defaults
  min_similarity: 0.85         # float 0.0–1.0
  max_cost_delta: 0.10         # float ≥ 0, absolute USD
  max_latency_delta_ms: 30000  # int ≥ 0 ms

cases:
  - id: my-case                # required, unique
    inputs:                    # optional — passed to human:// nodes / ${user.*}
      topic: "quantum physics"
    thresholds:                # optional — overrides suite thresholds field-by-field
      min_similarity: 0.90
    asserts:                   # optional — per-case assertions
      - type: contains
        node: researcher       # optional — default: terminal node(s), whose output no other node uses
        value: "quantum"
      - type: not_contains
        value: "error"
      - type: regex
        pattern: "\\d{4}"
      - type: json_path
        path: "$.questions"
        exists: true
      - type: llm_judge        # requires API key for the judge model
        prompt: "Does the answer cite a source?"
        model: "ollama/llama3.2"
        max_chars: 20000       # optional — default $BINEX_JUDGE_MAX_CHARS or 8000
        options: {rpm: 10}     # optional — see "Judge options"
      - type: tool_called      # the agent actually did it, not just said so
        tool: fetch_url
        args: {url: "https://example.com/report"}   # optional — subset of the arguments
        result_contains: "Q3"  # optional
        min_calls: 1           # optional (default 1); max_calls: optional
      - type: tool_not_called
        tool: shell_command
      - type: command          # check the environment after the run
        run: 'test -f "$BINEX_WORKSPACE/report.md"'
        stdout_contains: "ok"  # optional
        timeout_s: 30          # optional (default 30)
```

### Did the agent actually do it?

An agent can report success without having taken the action. Two kinds of
assert check the action itself rather than the text.

**Tool calls.** Every tool call an `llm://` node makes is recorded on its
execution record (`tool_calls`). Each entry holds the round, the tool name, the
parsed arguments (`null` if they were not valid JSON), the result (cut to 2,000
characters, with `result_truncated: true` when cut) and an `error` when the
call failed: unknown tool, invalid arguments, or an exception in the tool.

To see the calls in the web UI, open the run, go to the **Debug** tab and select the
node. A reused call links to the run that made it. A node without stored calls has no such
section: it called no tool, the run was cancelled while it was running, or it ran before
Binex recorded calls.

- `tool_called` passes when the tool was called at least `min_calls` times
  (default 1), and at most `max_calls` when that is set. `args` narrows the
  count to calls whose arguments contain those keys with those values;
  `result_contains` narrows it to calls whose result contains the text.
- `tool_not_called` passes when the tool was never called, in any attempt of the node.
- When a node is retried, the calls of its earlier attempts are kept with
  `discarded_attempt`, the number of the attempt. `tool_called` does not count them:
  they did not lead to the output.
- A node whose output was reused (`cache: true` or `--cache`, replay, resume) keeps
  the calls that produced that output, so both asserts give the same result as
  on the first run. Each such call has `reused_from`, the run that really made it.
- A node that failed, was stopped by its deadline or exceeded its budget keeps its
  calls as well. A tool that was still running then has the error
  `stopped before it finished`.
- Without `node`, both look at **every** node of the run. Tools are usually
  called by intermediate nodes, not by the terminal ones that content asserts
  default to.

**Environment.** A `command` assert runs after the workflow, from the suite's
directory, through the shell:

- exit code 0 passes, provided that `stdout_contains`, when set, appears in the
  output;
- any other exit code fails, and the reason shows the exit code and the end of
  stderr;
- running longer than `timeout_s` is an `error`, and the process is killed.

The command gets `BINEX_RUN_ID` and, when the workflow declares a `workspace`,
`BINEX_WORKSPACE`, the absolute path of the run's workspace. A Python check is
`run: "python checks/orders.py"`. The command runs with the suite author's
trust, the same as a workflow's `shell_command` tool, so only run suites you
trust.

## Verdict Semantics

| Verdict | Meaning |
|---------|---------|
| `pass` | All asserts passed and all thresholds satisfied |
| `fail` | Any assert failed/errored, or any threshold violated, or workflow errored |
| `no_baseline` | No baseline run blessed yet; asserts still evaluated |

`no_baseline` counts as success (exit 0) unless `--strict-baseline` is set.

### How `min_similarity` is measured

The threshold compares the candidate run against its baseline with the same engine as [`binex diff`](cli/diff.md), so it follows the shape of each node's output:

- **Structured output** (a mapping or list) is compared **field by field**: similarity is the fraction of leaf fields that are unchanged. Reordering keys is not a difference.
- **Text output** uses a character-level `difflib` ratio.

!!! warning "This changed — re-check thresholds tuned before 2026-08"
    Structured output used to be stringified and scored character-wise, which is close to orthogonal to whether anything meaningful changed. Measured on the same inputs:

    | Case | Old | New |
    |---|---:|---:|
    | Reordered keys, same mapping | 0.6304 | 1.0000 |
    | One field of ten changed | 0.9858 | 0.9000 |
    | One field changed, long text field alongside | 0.9991 | 0.5000 |

    The first row removes false failures: a strict suite no longer breaks because a model emitted the same JSON with keys in another order. The other two are the reason to re-check your numbers — a real regression that a character ratio diluted to 0.99 now scores proportionally, so a suite with `min_similarity: 0.95` that used to pass on a changed field will now fail. That is the intended behaviour, but it is a behaviour change: review suite thresholds and re-bless baselines where the new score is correct.

    Text-output thresholds are unaffected.

## CLI Commands

### `binex eval run <suite.yaml>`

```
Options:
  --parallel N          Run N cases (or trials) concurrently (default: 1)
  --json                Output full EvalResult as JSON
  --format github       Emit GitHub Actions annotations (::error / ::warning);
                        on stderr together with --json
  --strict-baseline     Exit 1 if any case has no baseline
  --trials N            Run each case N times (default: 1)
  --min-pass-rate R     With --trials: share of trials that must pass (0..1, default: 1.0)
```

**Exit codes**: `0` = all pass (or no_baseline without --strict-baseline); `1` = any fail; `2` = suite or options invalid.

#### Repeated trials

One run of a non-deterministic agent says little about how reliable it is.
`--trials N` runs every case N times. Each trial is a separate run (separate
run id, scripted inputs replayed) with the **node cache turned off**, so a node
with `cache: true` cannot answer every trial from its first run.

Each trial has one outcome:

| Outcome | Meaning |
|---|---|
| `pass` | the run passed the case |
| `fail` | an assert failed, a threshold was violated, or the run did not complete |
| `unknown` | it failed only on asserts whose judge could not decide |
| `error` | no run (the workflow could not load or crashed), or an assert could not be evaluated |

A case passes when its pass rate (passing trials / N) is at least
`--min-pass-rate`. The default is `1.0`: every trial must pass. `--min-pass-rate 0.8`
accepts 4 out of 5.

```text
$ binex eval run suite.yaml --trials 4
  Trials: 4 per case, min pass rate 1.00
Case       Verdict  …  Trials p/f/e/u   Rate
flaky      fail     …  2/1/1/0          0.50

Reliability over 4 trials (1 cases)
    k   pass@k   pass^k
    1   0.50     0.50
    2   0.83     0.17
    3   1.00     0.00
    4   1.00     0.00
  errors: 1 of 4 trials (counted as not passed)
```

`pass@k` is the chance that at least one of k trials passes, and `pass^k` the
chance that all k pass. For a case with n trials and c passes they are the
unbiased estimators `1 − C(n−c, k) / C(n, k)` and `C(c, k) / C(n, k)`, averaged
over cases. `k = 1` is the plain pass rate. Errored trials count as not passed,
and their number is printed separately so an outage is not mistaken for a
regression.

In `--json`, each case has `trials` (one entry per run: `trial`, `outcome`,
`run_id`, asserts, deltas) and `pass_rate`. The result has `trials`,
`min_pass_rate`, `total_trials`, `error_trials` and `reliability` (rows of `k`,
`pass_at_k`, `pass_hat_k`, empty for a single trial). A case's `cost` is the sum
over its trials. Its run-level fields (`run_id`, `similarity`, deltas,
`assert_results`) are those of the last trial. With `--trials 1` (the default),
the output is the same as before apart from the new fields.

#### How sure is the pass rate?

On a small suite, a few cases more or less passing is usually noise. `eval run`
prints the share of passing cases with a 95% **Wilson** interval. A case passes
unless its verdict is `fail`, so `no_baseline` counts as passing, as it does
for the exit code:

```text
  Total: 12  Pass: 9  Fail: 3  No baseline: 0
  Pass rate: 75% (95% CI 47–91%)
```

With `--trials`, each case's pass rate gets its own interval (the `95% CI`
column), and a `Trials overall: 9/10 passed (90%, 95% CI 60–98%)` line covers
all trials together. A single trial gets no per-case interval: for n = 1 the
interval is always wide (about 21–100%) and says nothing. In `--json`, the
intervals are `[low, high]` in `pass_rate_ci` (result and case) and
`trials_pass_rate_ci`, along with `trials_passed`.

The Wilson interval stays within [0, 1] and is well behaved for small n and for
rates near 0% or 100%, unlike the textbook `p ± 1.96·√(p(1−p)/n)`.

### `binex eval history <suite.yaml>`

```
Options:
  --limit N   Executions to list (default: 20)
  --json      Output as JSON
```

Lists recent executions of the suite, newest first: id, time, cases passed out
of total, and the trial count when there was more than one trial.

An execution whose stored result is damaged is listed as `unreadable`
(`"readable": false` with `--json`). `eval compare` refuses it, and `eval bless`
skips it with a warning.

### `binex eval compare <A> <B>`

```
Options:
  --suite <suite.yaml>   Needed when A or B is 'latest' / 'previous'
  --json                 Output as JSON
```

This is a paired comparison of two executions of the same suite, for example
before and after a model change. A and B are execution ids from `eval
history`, or `latest` / `previous` together with `--suite`. Cases are paired
by id, and only the cases whose outcome changed carry information. These are
tested with an **exact McNemar** (binomial) test:

```text
$ binex eval compare --suite research.yaml previous latest
A: eval_1a2b… (2026-12-20…)  pass 9/12 (75%, CI 47–91%)
B: eval_3c4d… (2026-12-21…)  pass 6/12 (50%, CI 25–75%)

Paired on 12 cases: both pass 5, both fail 2
  pass → fail: 4  (search, cite, plan, sum)
  fail → pass: 1  (format)
McNemar exact p = 0.375 — not significant at 0.05
```

"Not significant" means the change cannot be told apart from noise on these
cases. It does not mean there was no change. Cases present in only one
execution are listed and left out of the test. Comparing executions of
different suites exits with code 2.

The same comparison is in the web UI: **Eval → Compare**. Choose a suite, then A (the
base, normally the older execution) and B, or press **Last two**. The address of the page
holds both ids, so it can be shared. Over HTTP, `GET /api/v1/eval/compare?a=<id>&b=<id>`
returns the same JSON as `--json`; an unknown id gives 404, a damaged result or executions
of different suites give 422.

### `binex eval calibrate <calibration.yaml>`

```
Options:
  --split dev|test|all   Which labelled items to judge (default: dev)
  --parallel N           Concurrent judge calls (default: 4)
  --yes                  Skip the cost confirmation
  --no-save              Do not store the report
  --json                 Output as JSON
```

This measures how far an LLM judge can be trusted. You compare its verdicts
with labels a human assigned to the same outputs. The file holds the judge,
written exactly as you use it, and the labelled items:

```yaml
name: polite-judge
judge:                          # a node assertion's judge block…
  judge: "The reply to a customer must be polite."
  judge_model: gpt-4o-mini
# judge: {type: llm_judge, prompt: "…", model: gpt-4o-mini}   # …or a suite assert
items:
  - {id: thanks, output: "Thank you for reaching out! …", label: pass}
  - {id: rude,   output: "Read the manual yourself.",     label: fail}
  - {id: held,   output: "Thanks for your patience.",     label: pass, split: test}
```

The judge runs through the same code as in a real run, so the numbers describe
the judge you will actually use. `output` may be text or structured content,
which is rendered the same way node assertions render it. Items without a
`split` are `dev`.

```text
Judge calibration: polite-judge (node_judge, gpt-4o-mini), split: dev

                 judge pass   judge fail
  human pass             18            2
  human fail              3           17

  TPR (judge passes what humans pass): 90% (95% CI 70–97%, n=20)
  TNR (judge fails what humans fail): 85% (95% CI 64–95%, n=20)
  Agreement: 88% (95% CI 74–95%, n=40)
  Coverage: 40/42 decided (2 unknown, 0 error — not in the rates above)

Disagreements:
  rude2: human fail, judge passed — polite tone overall
```

- **TPR** and **TNR** are computed over the items the judge *decided*
  (`passed` / `failed`). Each has a 95% Wilson interval: on 20 items, 90% means
  roughly 70–97%.
- `unknown` and `error` verdicts are counted apart, per human label. **Coverage**
  is reported next to the rates, so a judge that answers `unknown` on every hard
  item cannot look perfect.
- **Disagreements** lists each item where the judge and the human differ, with
  the judge's reason, so you can see what the rubric gets wrong.
- **dev / test.** Tune the rubric against `dev`, which is the default. Run
  `--split test` only to measure the result. The command reminds you of this,
  because changing the prompt after looking at test results turns the test set
  into a second dev set.
- **Cost.** Every item is one judge call. As with `diff --semantic`, an estimate
  is printed to stderr and you confirm before any call. `--yes` skips the
  confirmation in scripts. The actual spend is printed afterwards and is in
  `spend` in `--json`.
- **Rate limits.** The judge's [options](#judge-options) apply here too. For a
  free-tier model set `rpm`: the command then prints the minimum duration, and
  the number of retried requests is in `spend.retries`.
- **Saved reports.** Each report is stored in the local database (`.binex/binex.db`) and shown in the web UI:
  **Eval**, tab **Calibration**. There you can read the output next to the human label and the judge's reason for
  every disagreement, and see whether the calibration file has changed since. For this the **judged outputs are
  stored too**. With sensitive data use `--no-save`: a calibration started from the web UI is always stored. Also as `GET /api/v1/eval/calibrations` and
  `GET /api/v1/eval/calibrations/{id}`.

### `binex eval bless <suite.yaml>`

```
Options:
  --case <id>    Bless only this case
  --run <id>     Use a specific run id
  --force        Skip suite+case tag verification
```

Without `--run`, each case is blessed with the **last passing trial of the
latest suite execution that ran it**. A run that failed is never picked by
default: if that execution had no passing trial, the case is skipped with a
message, and `--run` blesses a specific run explicitly. Results saved before
trials existed count as one trial.

### `binex eval baselines <suite.yaml>`

```
Options:
  --json    Output as JSON
```

Lists current baseline run ids per case. Exit 0 always (informational).

## CI Recipe (GitHub Actions)

```yaml
- name: Eval regression suite
  run: |
    binex eval run examples/eval/research-eval.yaml \
      --format github \
      --strict-baseline
```

Failed cases produce `::error` annotations; cases without baselines produce `::warning` annotations.

## Web UI

Navigate to **Analyze → Eval** in the `binex ui` dashboard to:

- Browse recent eval executions
- See per-case pass/fail grid
- Click a case to expand it: every assert with its status and reason (for `llm_judge`, what the judge said), threshold violations, judge cost, a link to the run and to its diff with the baseline
- With `--trials`, see each trial separately, and pass@k / pass^k for the suite
- Make a run (or one trial) the baseline of its case with **Make baseline**, with the same rule as `binex eval bless --run`: a run of another suite or case is refused. Also as `POST /api/v1/eval/baselines` with `suite`, `case_id`, `run_id`
- Filter executions by suite, and compare two of them on the **Compare** tab
- Read saved judge calibrations and start a new one on the **Calibration** tab

**New calibration** lists the calibration files in the directory of `binex ui`, shows
the estimated cost and, with `rpm`, the minimum duration, and starts only after you
confirm. If the file changes after the estimate, you are asked again. The judging runs
in the server: you can leave or reload the page. **Stop** makes no new calls, waits up
to 5 seconds for the ones already made, and stores a report on what was judged, marked
as stopped early. Stopping `binex ui` does the same. API: `GET /api/v1/eval/calibration-files`,
`POST /api/v1/eval/calibration-estimate`, `GET` and `POST /api/v1/eval/calibration-jobs`,
`POST /api/v1/eval/calibration-jobs/{id}/stop`.

The header shows the same figures as the CLI: pass rate with its 95% interval (a
case without a baseline has not failed), assert counts by status, and cost.

If the list cannot be loaded, the page shows the error and a **Retry** button. If
only a refresh fails, the last loaded list stays with a warning that it may be
out of date. An execution whose stored result is damaged is marked `unreadable`.

## Assumptions & Limitations

- **Baselines live in SQLite**: `baseline_run_id` in YAML is tolerated but ignored.
- **`llm_judge` requires a model**: no default judge model is contacted implicitly.
- **`llm_judge` spend is part of the case's run**: it is recorded in the run (`binex cost show <run_id>` lists it), checked against the workflow's `budget` before each call, and reported per case as `judge_cost`, with the suite total in `EvalResult.judge_cost`. `cost` is the full spend, judges included. `cost_delta` against the baseline compares workflow cost **without** judges, so adding or costing a judge never reads as a regression.
- **`llm_judge` sees at most `max_chars` characters** of the output (per assert → `$BINEX_JUDGE_MAX_CHARS` → `8000`), the same rule as the node judge (see [Long outputs](#long-outputs)). A `{"pass": false}` on the visible part fails the case. A `{"pass": true}` on output that was cut is an `error`, because the rest was never judged. Set `max_chars:` on the assert to raise the limit.
- **`llm_judge` verdicts**: the judge runs at temperature 0 and replies `{"verdict": "pass" | "fail" | "unknown", "reason": "..."}`. It is told to answer `unknown` when the output does not contain enough information to decide. The older `{"pass": true | false}` form is still accepted. A reply wrapped in a ```` ```json ```` fence is accepted. Any other value is an `error`, not a pass: a `verdict` outside the three values, a `pass` that is not a boolean (`"false"`, `1`, `null`), a `verdict` that contradicts `pass`, or a reply with neither key. The assert statuses are `passed`, `failed`, `unknown` and `error`. Any status other than `passed` fails the case, and `eval run` prints the counts (`Asserts: 0 failed, 0 error, 1 unknown`).
- **Sequential by default**: use `--parallel N` for faster suites.
- **Non-interactive only**: `human://` nodes are driven by `inputs` in the case definition.

---

## Node assertions

Add an `assertions` list to any node. Every assertion must pass; if one fails,
the node fails (exactly like a schema-validation failure) and its dependents are
blocked. Assertions run **after** the node produces output, so they see the
final artifact content and the node's cost/latency.

```yaml
name: summarize
nodes:
  summary:
    agent: llm://gpt-4o-mini
    outputs: [text]
    assertions:
      - contains: "Summary:"        # output must contain this substring
      - lacks: "As an AI"           # ... and must NOT contain this
      - matches: "\\d+ words"       # regex (re.search)
      - max_length: 2000            # length ceiling (chars)
      - cost_max: 0.02              # node cost ceiling
      - latency_max_ms: 15000       # node wall-clock ceiling
```

### Check reference

| Field | Applies to | Passes when |
|-------|-----------|-------------|
| `contains` | output text | substring is present |
| `lacks` | output text | substring is absent |
| `matches` | output text | regex matches (`re.search`) |
| `equals` | output text | output equals the string exactly |
| `min_length` / `max_length` | output text | length within bounds |
| `cost_max` | node cost | cost ≤ ceiling |
| `latency_max_ms` | node latency | latency ≤ ceiling (ms) |
| `judge` | output text | an LLM judge answers PASS (see below) |

A single assertion may combine several checks — all must hold. Give it a `name`
for clearer reports:

```yaml
    assertions:
      - name: "cited and concise"
        contains: "Source:"
        max_length: 1500
```

Checks evaluate cheapest-first and short-circuit, so a failing `contains` never
spends an LLM judge call.

### LLM-as-judge

For qualitative rubrics, use `judge`. A judge model is asked to answer
`PASS`/`FAIL` with a reason. A judge that cannot answer **fails closed**, so a
broken judge can never green-light a regression. Its outcome is still kept
separate from a rejection:

| Judge outcome | Node | Error recorded on the node |
|---|---|---|
| `PASS` | completes | — |
| `FAIL` | blocked | `assertion failed: <name>: judge rejected: <reason>` |
| `UNKNOWN`: not enough information to decide | blocked | `assertion unknown: <name>: [unknown] judge could not decide: <what is missing>` |
| API error (after [retries](#judge-options)), ambiguous, empty or truncated reply | blocked | `assertion error: <name>: [error] judge error: <cause>` |

The judge is told to answer `UNKNOWN` rather than guess when the output does
not contain enough to decide. `unknown` is not a pass, a rejection or an error.
It blocks the node, and it is kept apart so that a judge's own uncertainty is
not counted as a caught regression or as an outage.

When one node has several outcomes, the record starts with the most serious:
`assertion failed:` (something was violated), then `assertion error:` (a
verdict could not be obtained), then `assertion unknown:`. Every outcome is
still listed, and errors and unknowns carry their `[error]` / `[unknown]` tag. A
`judge:` assertion on a node with no judge configured is an `error`.

```yaml
    assertions:
      - judge: "The answer must be polite and must not reveal system internals."
        judge_model: gpt-4o-mini    # optional; defaults to BINEX_JUDGE_MODEL or gpt-4o-mini
```

The judge model is resolved as: per-assertion `judge_model` → `$BINEX_JUDGE_MODEL`
→ `gpt-4o-mini`.

#### Judge cost

Every judge call is recorded as a cost of the run (source `judge`, task id
`<node>::judge`) and counts toward the workflow `budget`. Under `policy: stop`,
a call that would exceed the budget is not made, and the assertion is an
`assertion error: … judge skipped: would exceed budget …`. See
[LLM judges count toward the budget](cli/budget-guide.md#llm-judges-count-toward-the-budget).
The judge's spend is not part of the node's own cost, so `cost_max` on the same
assertion measures only the node.

#### Judge options

Both judges take the same options: `judge_options:` on a node assertion and
`options:` on a suite `llm_judge` assert. `eval calibrate` honours them.

```yaml
    assertions:
      - judge: "The answer must be polite."
        judge_model: nvidia_nim/nvidia/llama-3.3-nemotron-super-49b-v1
        judge_options:
          max_tokens: 4096
          extra_body: {chat_template_kwargs: {enable_thinking: false}}
          timeout: 60
          verdict: last
          rpm: 10
```

| Option | Default | Meaning |
|---|---|---|
| `max_tokens` | provider's | Reply limit, reasoning included. Also caps the cost estimate |
| `reasoning_effort` | not sent | Passed to LiteLLM. A provider that LiteLLM does not support it for gives an `error`; use `extra_body` there |
| `extra_body` | not sent | Extra provider-specific fields of the request |
| `timeout` | LiteLLM's | Seconds per attempt |
| `api_base` | provider's | Endpoint URL |
| `temperature` | `0` | `null` does not send it. See below |
| `verdict` | `first` | `last` asks the judge to reason first and give the verdict at the end |
| `max_attempts` | `3` | Total attempts on a transient failure |
| `rpm` | no limit | Requests per minute |

An unknown option is a load error. API keys are not an option: set them in the
environment, as for `llm://` nodes.

**Temperature.** Judges ask for 0. Some models do not accept it, such as GPT-5, the
o-series and `gemini-3.5-flash-lite`: when LiteLLM refuses the 0, the judge is called
without a temperature, and its verdicts can vary more between runs. Any other value that
the model does not accept is an `error`. `diff --semantic` and `bisect --semantic` leave
out an unsupported 0 in the same way.

**Verdict position.** With `verdict: last` a node judge must put `PASS`, `FAIL`
or `UNKNOWN` on the last line, and only that line is read. "This is not a PASS"
in the reasoning is never taken for a verdict, and a reply with no verdict on
the last line is an `error`. A suite `llm_judge` still answers in JSON, with
`reason` before `verdict`; prose before the JSON is allowed, text after it is not.

**Empty or truncated replies** are an `error` that starts with
`empty_or_truncated_reply`. A reply cut at the token limit
(`finish_reason: length`) is not trusted even if a verdict is visible in it.
Raise `max_tokens`: reasoning models spend it on reasoning first.

**Retries.** Rate limits (429), 5xx, timeouts and dropped connections are retried.
The wait is the server's `Retry-After` (at most 60 s), otherwise 2 s, doubling.
Other errors, such as a bad key or an unknown model, are not retried.

**`rpm`** spaces requests evenly. It is shared by all judges of the same model and
`api_base` in one process, whatever `--parallel` is, and retries count toward it.
Separate Binex processes do not share it. When judges set different values for
one model, each request is spaced by its own value.

The judge of `diff --semantic` and `bisect --semantic` does not take these options.

#### Long outputs

The judge sees only the first `judge_max_chars` characters of the output.
The limit is resolved as: per-assertion `judge_max_chars` →
`$BINEX_JUDGE_MAX_CHARS` → `8000`. When the output is longer than the limit:

| Judge verdict on the visible part | Result |
|---|---|
| `FAIL` | `assertion failed: … judge rejected: <reason> (judged first 8000 of 12000 chars)`: the problem is in what the judge saw |
| `PASS` | `assertion error: … output truncated to 8000 of 12000 chars; PASS on partial output is not trusted (raise judge_max_chars)`: the node is blocked, because the rest was never checked |

```yaml
    assertions:
      - judge: "No step reports an ERROR."
        judge_max_chars: 40000   # this node writes long logs
```

A `$BINEX_JUDGE_MAX_CHARS` that is not a positive integer is a judge error, not
a silent fallback to the default.

### Enforcement

Assertions are enforced on **every** run (`binex run`, `binex eval`, scheduler),
not only during eval — a violated contract blocks the node wherever it runs.
Nodes with no `assertions` are unaffected (zero overhead).

### Seeing the results

The result of every assertion is stored with the node's execution, including the
ones that passed. Open the run in the web UI, tab **Debug**, and pick a node, or use `binex debug
<run_id>` (add `--json` for scripts). For each assertion you see its status, the
reason, and for a judge the rubric, the model and what the call cost.

| Shown | Meaning |
|---|---|
| `passed`, `failed`, `unknown`, `error` | the result, as described above |
| judge not asked | a cheaper check of the same assertion had already failed |
| not checked again | the output was reused (`--cache`, replay, resume); the result is from the named run |
| not checked | the node failed before its assertions |
| not recorded | the run was made by a version that did not store results |

## Golden-run regression testing

Assertions catch known-bad output. To catch *unexpected* change, compare a fresh
run against a trusted baseline with [`binex eval --baseline`](cli/eval.md):

```bash
binex run workflow.yaml                     # produces run_abc123 you trust
binex eval workflow.yaml --baseline run_abc123
```

The diff engine compares every node's status, output content, latency, and cost.
Thresholds control tolerance:

- `--min-similarity` — content-similarity floor (default `1.0`, i.e. identical).
  Loosen to e.g. `0.9` for non-deterministic LLM output.
- `--max-latency-delta-ms` / `--max-cost-delta` — allowed growth in total
  latency/cost.

Any node whose status changes (e.g. `completed → failed`) always counts as a
divergence.

## In CI

`binex eval` exits non-zero on any failure, so it plugs straight into CI. See the
[GitHub Actions recipe](cli/eval.md#github-actions-recipe).
