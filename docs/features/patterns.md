# Pattern Nodes

A pattern node is one node in the YAML that becomes several steps when the workflow is loaded. You see the
steps, with their own prompts, costs and outputs, in every run.

## Quick start

```yaml
name: review_pipeline
nodes:
  fetch:
    agent: llm://gpt-4o-mini
    system_prompt: "Summarize the document."
    outputs: [summary]

  review:
    pattern: critic
    agent: llm://gpt-4o
    depends_on: [fetch]
    outputs: [result]
    config:
      rounds: 2

  publish:
    agent: llm://gpt-4o-mini
    system_prompt: "Format the reviewed content for publication."
    inputs:
      text: "${review.result}"
    outputs: [article]
    depends_on: [review]
```

`review` becomes `review.draft → review.critique → review.refine`. `publish` waits for `review.refine`, and
`${review.result}` is the output of that last step.

## Declaring a pattern node

```yaml
nodes:
  my_node:
    pattern: critic               # one of the 9 patterns
    agent: llm://gpt-4o-mini      # default model of all steps
    system_prompt: "Be concise."  # put before the prompt of every step
    outputs: [result]             # outputs of the last step
    config:
      rounds: 2                   # settings of the pattern, see below
      temperature: 0.3            # any other key is a model setting of every step
      steps:                      # changes to single steps, all optional
        critique:
          model: llm://gpt-4o
          prompt: "List factual errors only."
          max_retries: 3
```

A step has only the keys `model`, `prompt` and `max_retries`. For numbered steps, `worker` stands for every
`worker_1`, `worker_2`, ...; an entry with the number wins, and one with a
number that is too high is ignored with a warning. An unknown step or key is an error.

### Other node fields

| Field | Applies to |
|---|---|
| `when` | the whole pattern: if the condition is not met, every step is skipped |
| `cache`, `tools`, `retry_policy`, `deadline_ms`, `heartbeat_timeout_ms`, `fallbacks`, `routing`, `cao` | every step |
| `budget` | every step separately, so the pattern can spend it several times |
| `output_schema`, `repair` | the step that writes the result: the last one; `actor` in `reflexion`, `executor` in `plan_execute` |
| `assertions` | the result, see [Assertions](#assertions) |

Any other field, such as `foreach`, `back_edge` or `workspace`, is an error when the workflow is loaded. A
`back_edge` of another node can return to a step: `target: review.draft`. The pattern then runs all its rounds
again.

### What a step receives

- The outputs of the steps it works on, labelled with the step name. `refine` and both `revise` steps get the
  first version together with the remarks on it; `verifier` gets the plan and the result.
- The node's `inputs` and the outputs of its `depends_on` go to the first step; in `debate` and `best_of_n`, to
  every agent or variant.
- What every step must know, such as the task, belongs in the node's `system_prompt`.

## Repeating patterns

`critic` and `debate` run `rounds` times: always exactly that many, 1 by default.

`reflexion` and `plan_execute` repeat until the last step answers `DONE`, at most `max_iterations` times, 3 by
default. **They can therefore cost up to three times a single pass.** Binex adds the request to answer `DONE` to
the prompt of the last step, also to your own. The word must stand alone on the first or the last line.

- Every step of a new round runs again, and its first step (in `debate`, every agent) also receives the last
  result and the remarks on it.
- After the last allowed round the last result is taken, without a question on the terminal.
- `reflexion` and `plan_execute` pass on the work of `actor` or `executor`, not the review of it.

## Built-in patterns

### `critic`

**draft → critique → refine**

```yaml
pattern: critic
agent: llm://gpt-4o-mini
outputs: [result]
config:
  rounds: 2        # default: 1
  steps:
    critique:
      model: llm://gpt-4o
```

### `debate`

**agent_1..N (parallel) → collector → judge**

```yaml
pattern: debate
agent: llm://gpt-4o-mini
system_prompt: "Should the company move to a four-day week?"
outputs: [verdict]
config:
  agents: 2        # default: 2
  rounds: 1        # default: 1
  steps:
    agent_1:
      prompt: "Argue strongly in favour of the proposal."
    agent_2:
      prompt: "Argue strongly against the proposal."
    judge:
      model: llm://gpt-4o
```

### `best_of_n`

**variant_1..N (parallel) → judge**

```yaml
pattern: best_of_n
agent: llm://gpt-4o-mini
outputs: [best]
config:
  variants: 3      # default: 3
  temperature: 1.0
  steps:
    judge:
      prompt: "Pick the best variant and return it unchanged."
```

### `reflexion`

**actor → reflector**, repeated until `DONE`

```yaml
pattern: reflexion
agent: llm://gpt-4o-mini
outputs: [result]
config:
  max_iterations: 3   # default: 3
  steps:
    reflector:
      prompt: "Check the attempt against the task."
```

### `scatter`

**mapper → worker_1..N (parallel) → reducer**

Binex adds to the prompts, also to your own, that the mapper numbers the sub-tasks, up to `max_workers`, and that
each worker does the one with its number. All workers are always called: a worker without a sub-task answers
`NO SUB-TASK`, so set `max_workers` close to the number of sub-tasks you expect.

```yaml
pattern: scatter
agent: llm://gpt-4o-mini
outputs: [summary]
config:
  max_workers: 4      # number of workers, default: 10
  steps:
    worker:
      prompt: "Process the assigned sub-task."
```

### `fsm`

One step per state, run once, in the listed order. There are no transition conditions; for a condition use
`when`, for a loop `back_edge`, both on ordinary nodes.

```yaml
pattern: fsm
agent: llm://gpt-4o-mini
outputs: [summary]
config:
  states: [collect, process, report]   # default: [start, end]
  steps:
    collect:
      prompt: "Collect the open requests."
    process:
      prompt: "Process them."
    report:
      prompt: "Summarize the completed work."
```

### `constitutional`

**generate → critique_principles → revise**

```yaml
pattern: constitutional
agent: llm://gpt-4o-mini
outputs: [result]
config:
  steps:
    critique_principles:
      prompt: "List violations of these principles: be accurate; avoid harmful content."
```

### `chain_of_verification`

**generate → extract_claims → verify_each → revise**

```yaml
pattern: chain_of_verification
agent: llm://gpt-4o-mini
outputs: [answer]
config:
  steps:
    verify_each:
      model: llm://gpt-4o
```

### `plan_execute`

**planner → executor → verifier**, repeated until `DONE`

```yaml
pattern: plan_execute
agent: llm://gpt-4o-mini
outputs: [result]
config:
  max_iterations: 3   # default: 3
  steps:
    planner:
      prompt: "Break the task into numbered steps."
```

## Assertions

`assertions` on a pattern node check its result. They are the same as on any other node, see
[Node assertions](../eval.md#node-assertions). If the pattern repeats, they are checked, and a judge is paid,
once, after the last round. `cost_max` and `latency_max_ms` measure the last step, not the whole pattern.

## Chaining patterns

Pattern nodes can depend on each other:

```yaml
nodes:
  brainstorm:
    pattern: scatter
    agent: llm://gpt-4o-mini
    outputs: [ideas]
    config:
      max_workers: 3

  polish:
    pattern: critic
    agent: llm://gpt-4o-mini
    outputs: [result]
    depends_on: [brainstorm]   # waits for brainstorm.reducer
```

## Web UI

Open the **Node Palette** in the DAG editor (bottom-left panel) to drag pattern types onto the canvas. Each pattern node renders as a collapsed group. Click **Expand** to see internal steps. Use the sidebar to configure per-step model and prompt overrides.
