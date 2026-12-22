# Judge options, reasoning-first verdicts, retry and throttle (#171)

Approved 2026-12-22. Covers both eval judges: the node `judge:` assertion and the
suite `llm_judge` assert. `eval calibrate` runs the same code and gets the same
behaviour. The semantic judge of `diff` / `bisect --semantic` is out of scope.

## Options

`JudgeOptions` (`models/judge_options.py`, unknown keys rejected), set as
`judge_options:` on a node assertion and `options:` on an `llm_judge` assert:
`max_tokens`, `reasoning_effort`, `extra_body`, `timeout`, `api_base`,
`verdict: first|last` (default `first`), `max_attempts` (default 3), `rpm`
(default: no limit). No `api_key`: keys stay in the environment.

## Behaviour

- **One call path.** `eval/judge_call.py::call_judge` is the only place that calls
  the model for either judge: budget reservation, throttle, retry, reply check, settle.
- **`verdict: last`.** Node: the prompt asks for reasoning, then the verdict on the
  last line; only the last non-empty line is parsed, so "this is not a PASS" in the
  reasoning is never read as a verdict. Suite: JSON with `reason` before `verdict`,
  taken from the last JSON object when prose precedes it.
- **Empty or truncated reply** (`finish_reason: length`, even with a visible verdict)
  is `error` with `empty_or_truncated_reply`.
- **Retry** only on 429, 5xx, timeouts and dropped connections. The wait is
  `Retry-After` (at most 60 s), otherwise 2 s doubling. The classifier and loop move
  from `adapters/llm.py` to `llm_retry.py` and are shared; the adapter is unchanged.
- **No nested retry.** LiteLLM's OpenAI SDK client retries twice by itself. It is
  switched off with `max_retries=0`. LiteLLM drops that for some OpenAI-compatible
  providers (nvidia_nim), which also need `allowed_openai_params`; for others
  (anthropic, ollama) that flag would leak `max_retries` into the request body.
- **Throttle.** `rpm` spaces call starts evenly, process-wide per (model, api_base).
  Retries take a slot too.
- **Accounting.** Retries are counted in `JudgeLedger.retries` and reported by
  `eval calibrate`. The estimate honours `max_tokens` and allows for written reasoning.

## Plan

1. `llm_retry.py`, adapter delegates to it.
2. `JudgeOptions` on `Assertion`, `EvalAssert`, calibration set.
3. `judge_call.py` + throttle; both judges and the ledger use it.
4. Calibrate output, tests over real HTTP, docs, CHANGELOG, CLAUDE.md.
