# Budget & Cost Tracking Guide

Practical guide to controlling and monitoring LLM spend in Binex workflows.

## Quick Start

### 1. Add budget to your workflow

```yaml
name: my-pipeline
budget:
  max_cost: 5.00
  policy: stop        # "stop" or "warn"

nodes:
  summarize:
    agent: llm://openai/gpt-4o
    inputs: { text: "${user.text}" }
    outputs: [summary]
  translate:
    agent: llm://anthropic/claude-sonnet-4-20250514
    inputs: { text: "${node.summarize.summary}" }
    outputs: [translation]
    depends_on: [summarize]
```

### 2. Run the workflow

```bash
binex run workflow.yaml --var text="Hello world"
```

### 3. Inspect costs

```bash
binex cost show <run_id>
binex cost history <run_id>
```

## Budget Policies

| Policy | Behavior | Use case |
|--------|----------|----------|
| `stop` | Skips remaining nodes, sets status `"over_budget"` | Hard spending limits, production |
| `warn` | Logs warning to stderr, continues execution | Development, monitoring |

### `policy: stop` — hard limit

```yaml
budget:
  max_cost: 1.00
  policy: stop
```

Output when budget exceeded:

```
Run: run_abc123 — over_budget
Cost: $1.12
Budget: $1.00 (remaining: $-0.12)
Budget exceeded — run stopped
Spent: $1.12 / Budget: $1.00
```

Skipped nodes appear in `RunSummary.skipped_nodes`. A running node is never interrupted.

**Nodes that are ready at the same time** start together only if their estimated costs fit into what is left of
the budget. The others are not skipped: they wait until the running nodes finish and their real cost is known.
The log (level `INFO`) says which node waits and why.

| Node | Estimate |
|---|---|
| with `cost: {estimate: 0.20}` | that amount |
| `llm://` | the price of its prompt and of `max_tokens`, or of 4,096 completion tokens if it is not set |
| no known price, but with a node `budget` | the node's budget |
| `local://`, `human://`, `cao://` | $0 |
| anything else, such as `a2a://` | unknown: it starts at once, with a warning |

- An estimate never stops a run. If nothing that costs money is running, one node starts even if its estimate
  does not fit. An estimate that is too high only makes the run slower: set `max_tokens` or `cost.estimate`.
- The limit can still be exceeded by a single node that costs more than its estimate, by tool-calling rounds and
  by retries, because these are not part of the estimate.

### `policy: warn` — soft limit

```yaml
budget:
  max_cost: 10.00
  policy: warn
```

All nodes execute. A warning is logged to stderr when cost exceeds `max_cost`.

### LLM judges count toward the budget

Calls made by LLM judges (a node assertion `judge:` or an eval-suite
`llm_judge`) are part of what the run costs, so they count toward
`max_cost`. A judge call that does not fit is not made at all:

1. Binex estimates the call (prompt tokens plus a short verdict) on the judge
   model's price.
2. It reserves that amount against what the run has spent plus what other
   judge calls have already reserved. Concurrent judges therefore cannot share
   the last of the budget.
3. If the call would exceed `max_cost`:
    - `policy: stop`: the judge is **not called**. The assertion is an
      `error` (`judge skipped: would exceed budget $0.0500 ($0.0495 spent,
      est. $0.0008)`), the node is blocked, no further nodes are started, and
      the run ends `over_budget`.
    - `policy: warn`: the judge is called and a warning is logged.

The recorded cost is always the actual one, not the estimate. If the judge
model has no known price (a custom model behind a proxy), the call cannot be
checked in advance. It is made, and a warning is logged.

**Where prices come from.** Prices come from litellm's price map first. For
`openrouter/*` models it does not cover (most of them), Binex falls back to
OpenRouter's public model list, `GET https://openrouter.ai/api/v1/models`. The
request sends no key and no data of yours. The list is fetched on first use and
cached for 24 hours in `.binex/cache/openrouter-models.json`. If the fetch
fails, a stale copy is still used. Set `BINEX_PRICING_OFFLINE=1` to disable
the request; a cached copy is still used. Free OpenRouter models are priced at
$0, not reported as unknown.

**Reasoning models.** A judge call is estimated at about 80 completion tokens,
which is a verdict line. A reasoning model can spend thousands of tokens before
answering: a live call used about 3,500. When litellm or OpenRouter's list
marks the model as reasoning, the estimate budgets 4,096 completion tokens
instead, and `--semantic` / `eval calibrate` show "(reasoning model)" next to
the model. The call itself is not capped, so reasoning is never cut off.

Judge spend is recorded under `<node>::judge` with source `judge`. It is in the
run's total, but **not** in the node's own cost: a node's `cost_max` assertion
and per-node budget measure the node, whether or not a judge checks it.

## Per-Node Budget

Individual nodes can have their own `max_cost` limit. Policy is inherited from the workflow level (default: `stop`).

### Shorthand syntax

```yaml
nodes:
  cheap_node:
    agent: llm://gpt-4o-mini
    outputs: [draft]
    budget: 0.50        # equivalent to budget: { max_cost: 0.50 }
```

### Full form

```yaml
nodes:
  expensive_node:
    agent: llm://gpt-4o
    outputs: [result]
    budget:
      max_cost: 3.00
```

### Interaction with workflow budget

When both are set, the effective limit is `min(node_budget, remaining_workflow_budget)`:

```yaml
budget:
  max_cost: 5.00      # workflow total
  policy: stop

nodes:
  a:
    budget: 3.00       # effective: min(3.00, 5.00) = 3.00
  b:
    budget: 4.00       # if a cost $2.50: effective = min(4.00, 2.50) = 2.50
    depends_on: [a]
```

### Per-node budget works without workflow budget

```yaml
# No workflow budget — per-node limits still enforced (default policy: stop)
nodes:
  expensive:
    agent: llm://gpt-4o
    outputs: [result]
    budget: 2.00
```

### Cost show with per-node budget

```bash
$ binex cost show run_abc123

Node breakdown:
cheap_node           $0.30  (budget: $0.50, remaining: $0.20)
expensive_node       $2.80  (budget: $3.00, remaining: $0.20)
unbounded_node       $1.10
```

### Retry behavior

When a node with budget fails and has `max_retries > 1`:
- **Before retry:** orchestrator checks remaining node budget
- **`policy: stop`** → retry skipped, node marked failed
- **`policy: warn`** → user prompted: "Continue? [y/N]"

## Cost Inspection Commands

### `binex cost show <run_id>` — summary

```bash
$ binex cost show run_f7a1b2c3

Run: run_f7a1b2c3

Total cost: $3.47
Budget: $5.00
Remaining: $1.53

Node breakdown:
summarize            $1.23
translate            $2.24

Judge: $0.000812 (2 calls; included in the total and the budget)
```

The `Judge` line appears only when the run has LLM-judge calls.

JSON output (for scripts/CI):

```bash
$ binex cost show run_f7a1b2c3 --json
```

```json
{
  "run_id": "run_f7a1b2c3",
  "total_cost": 3.47,
  "judge_cost": 0.0,
  "currency": "USD",
  "budget": 5.0,
  "remaining_budget": 1.53,
  "nodes": [
    {
      "task_id": "summarize",
      "cost": 1.23,
      "source": "llm_tokens",
      "prompt_tokens": 512,
      "completion_tokens": 256,
      "model": "gpt-4o"
    },
    {
      "task_id": "translate",
      "cost": 2.24,
      "source": "llm_tokens",
      "prompt_tokens": 1024,
      "completion_tokens": 430,
      "model": "claude-sonnet-4-20250514"
    }
  ]
}
```

`budget` and `remaining_budget` fields appear only when the workflow defines a `budget` section.

### `binex cost history <run_id>` — chronological events

```bash
$ binex cost history run_f7a1b2c3

Cost history for run_f7a1b2c3:

2026-03-11 14:22:01  summarize            $1.23  (llm_tokens)
2026-03-11 14:22:05  translate            $2.24  (llm_tokens)
```

JSON output:

```bash
$ binex cost history run_f7a1b2c3 --json
```

```json
{
  "run_id": "run_f7a1b2c3",
  "records": [
    {
      "id": "cost_a1b2c3",
      "task_id": "summarize",
      "cost": 1.23,
      "currency": "USD",
      "source": "llm_tokens",
      "timestamp": "2026-03-11T14:22:01.123456+00:00"
    },
    {
      "id": "cost_d4e5f6",
      "task_id": "translate",
      "cost": 2.24,
      "currency": "USD",
      "source": "llm_tokens",
      "timestamp": "2026-03-11T14:22:05.456789+00:00"
    }
  ]
}
```

## Cost Sources

| Source | Adapter | Description |
|--------|---------|-------------|
| `llm_tokens` | LLM | Calculated via `litellm.completion_cost()` |
| `llm_tokens_unavailable` | LLM | Model not in pricing table; tokens recorded, cost $0 |
| `agent_report` | A2A | Cost reported by the remote agent |
| `local` | Local, Human | Always $0 |
| `unknown` | A2A | Remote agent did not report cost |
| `judge` | LLM judges | Node-assertion, eval-suite `llm_judge` and their budget checks. Task id `<node>::judge`; in the run total and `judge_cost`, not in node costs. Unpriced models are recorded with tokens, cost $0 and `provenance: unpriced` |
| `replay` | `binex replay-call` | Experimentation spend; excluded from run totals |

## Common Patterns

### No budget — cost tracking only

```yaml
name: unbudgeted
nodes:
  worker:
    agent: llm://openai/gpt-4o
    outputs: [result]
```

```bash
binex run workflow.yaml
binex cost show <run_id>    # costs still recorded
```

### CI/CD — fail on overspend

```bash
REMAINING=$(binex cost show "$RUN_ID" --json | jq '.remaining_budget')
if (( $(echo "$REMAINING < 0" | bc -l) )); then
  echo "Budget exceeded!" && exit 1
fi
```

### Cost estimates for planning

```yaml
nodes:
  expensive:
    agent: llm://openai/gpt-4o
    outputs: [result]
    cost:
      estimate: 2.50
```

With `policy: stop` the estimate also decides which nodes may run
[at the same time](#policy-stop-hard-limit). Otherwise it does not affect execution.

## Data Storage

Cost records live in `.binex/binex.db` in the `cost_records` table. Each record links to a `run_id` and `task_id` (node).

## See Also

- [`binex cost`](cost.md) — CLI reference
- [Workflow Format — Budget](../workflows/format.md#budget-budgetconfig) — YAML schema
- [`binex run`](run.md) — running workflows
