"""#147: judge spend is recorded and counted against the workflow budget.

Real litellm response objects (``mock_response``), so tokens and cost come from
litellm itself; only the network is avoided.
"""

from __future__ import annotations

import asyncio

import litellm
import pytest

from binex.cost_simulation import response_spend
from binex.eval.judge_ledger import JudgeLedger, judge_task_id
from binex.models.cost import BudgetConfig, CostRecord
from binex.models.execution import RunSummary
from binex.stores.backends.memory import InMemoryExecutionStore

MODEL = "gpt-4o-mini"  # priced in litellm's offline model map


async def _mock_response(text: str = "PASS: ok", model: str = MODEL):
    return await litellm.acompletion(
        model=model, messages=[{"role": "user", "content": "x"}], mock_response=text,
    )


async def _store_with_spend(spent: float) -> InMemoryExecutionStore:
    store = InMemoryExecutionStore()
    await store.create_run(RunSummary(
        run_id="r", workflow_name="wf", status="running", total_nodes=1,
    ))
    if spent:
        await store.record_cost(CostRecord(
            id="c0", run_id="r", task_id="n1", cost=spent, source="llm_tokens",
        ))
    return store


# ---------------------------------------------------------------------------
# response_spend — one helper for tokens + cost of a litellm response
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_response_spend_reads_tokens_and_cost() -> None:
    spend = response_spend(await _mock_response(), MODEL)
    assert spend.prompt_tokens and spend.completion_tokens
    assert spend.cost is not None and spend.cost > 0


@pytest.mark.asyncio
async def test_response_spend_unpriced_model_has_no_cost() -> None:
    spend = response_spend(await _mock_response(model="openai/no-such-model-x"),
                           "openai/no-such-model-x")
    assert spend.cost is None
    assert spend.prompt_tokens is not None


def test_response_spend_tolerates_a_bare_dict() -> None:
    spend = response_spend({"choices": [{"message": {"content": "PASS"}}]}, MODEL)
    assert (spend.cost, spend.prompt_tokens, spend.completion_tokens) == (None, None, None)


def test_judge_task_id() -> None:
    assert judge_task_id("writer") == "writer::judge"


# ---------------------------------------------------------------------------
# JudgeLedger
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_settle_records_a_judge_cost_record() -> None:
    store = await _store_with_spend(0.0)
    ledger = JudgeLedger(store, "r", budget=None)
    res = await ledger.reserve(MODEL, "prompt")
    await ledger.settle(res, task_id="n1::judge", model=MODEL, response=await _mock_response())

    [rec] = [r for r in await store.list_costs("r") if r.source == "judge"]
    assert rec.task_id == "n1::judge" and rec.model == MODEL and rec.cost > 0
    assert rec.prompt_tokens and rec.completion_tokens
    assert ledger.calls == 1 and ledger.spent == pytest.approx(rec.cost)


@pytest.mark.asyncio
async def test_unpriced_response_is_recorded_with_tokens_and_zero_cost() -> None:
    store = await _store_with_spend(0.0)
    ledger = JudgeLedger(store, "r", budget=None)
    model = "openai/no-such-model-x"
    res = await ledger.reserve(model, "prompt")
    await ledger.settle(res, task_id="n1::judge", model=model,
                        response=await _mock_response(model=model))
    [rec] = await store.list_costs("r")
    assert rec.cost == 0.0 and rec.provenance == "unpriced" and rec.prompt_tokens


@pytest.mark.asyncio
async def test_failed_call_records_nothing_and_releases_the_reservation() -> None:
    store = await _store_with_spend(0.0)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=1.0, policy="stop"))
    res = await ledger.reserve(MODEL, "prompt")
    assert ledger.reserved > 0
    await ledger.settle(res, task_id="n1::judge", model=MODEL, response=None)
    assert ledger.reserved == 0
    assert await store.list_costs("r") == []


@pytest.mark.asyncio
async def test_stop_policy_refuses_a_call_that_would_exceed(monkeypatch) -> None:
    store = await _store_with_spend(0.0495)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 0.0008)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="stop"))

    res = await ledger.reserve(MODEL, "prompt")

    assert res.allowed is False
    assert res.reason == (
        "judge skipped: would exceed budget $0.0500 ($0.0495 spent, est. $0.0008)"
    )
    assert ledger.exceeded is True
    assert ledger.reserved == 0


@pytest.mark.asyncio
async def test_stop_policy_allows_a_call_that_fits(monkeypatch) -> None:
    store = await _store_with_spend(0.0465)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 0.0008)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="stop"))
    res = await ledger.reserve(MODEL, "prompt")
    assert res.allowed is True and ledger.exceeded is False


@pytest.mark.asyncio
async def test_prior_cost_counts(monkeypatch) -> None:
    store = await _store_with_spend(0.0)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 0.01)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="stop"),
                         prior_cost=0.045)
    assert (await ledger.reserve(MODEL, "p")).allowed is False


@pytest.mark.asyncio
async def test_warn_policy_calls_anyway_and_logs(monkeypatch, caplog) -> None:
    store = await _store_with_spend(0.0495)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 0.0008)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="warn"))
    with caplog.at_level("WARNING"):
        res = await ledger.reserve(MODEL, "prompt")
    assert res.allowed is True and ledger.exceeded is False
    assert "would exceed budget" in caplog.text


@pytest.mark.asyncio
async def test_unpriced_model_is_called_with_a_warning(monkeypatch, caplog) -> None:
    store = await _store_with_spend(0.0499)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: None)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="stop"))
    with caplog.at_level("WARNING"):
        res = await ledger.reserve("my-proxy/model", "prompt")
    assert res.allowed is True
    assert "cannot be checked against the budget" in caplog.text


@pytest.mark.asyncio
async def test_concurrent_reservations_cannot_share_the_last_dollar(monkeypatch) -> None:
    """Two judges racing for the same remaining budget: only one gets it."""
    store = await _store_with_spend(0.040)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 0.006)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=0.05, policy="stop"))

    results = await asyncio.gather(*(ledger.reserve(MODEL, "p") for _ in range(2)))

    assert sorted(r.allowed for r in results) == [False, True]


@pytest.mark.asyncio
async def test_settled_spend_counts_for_the_next_reservation(monkeypatch) -> None:
    store = await _store_with_spend(0.0)
    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda m, p: 1e-6)
    resp = await _mock_response()
    actual = response_spend(resp, MODEL).cost
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=actual + 1e-7, policy="stop"))

    first = await ledger.reserve(MODEL, "p")
    await ledger.settle(first, task_id="n1::judge", model=MODEL, response=resp)
    second = await ledger.reserve(MODEL, "p")

    assert first.allowed is True and second.allowed is False


@pytest.mark.asyncio
async def test_stop_budget_now_covers_openrouter_models(monkeypatch, tmp_path) -> None:
    """#159: an openrouter/* model priced from the catalog can be refused under
    policy stop; before, it was unpriced and always called."""
    import json as _json
    import time as _time

    import binex.model_catalog as catalog

    path = tmp_path / "openrouter-models.json"
    path.write_text(_json.dumps({"fetched_at": _time.time(), "data": [
        {"id": "openai/gpt-4o-mini", "supported_parameters": [],
         "pricing": {"prompt": "0.00000015", "completion": "0.0000006"}},
    ]}))
    monkeypatch.setattr(catalog, "cache_path", lambda: path)
    catalog.clear_memo()
    store = await _store_with_spend(0.0)
    ledger = JudgeLedger(store, "r", budget=BudgetConfig(max_cost=1e-9, policy="stop"))

    res = await ledger.reserve("openrouter/openai/gpt-4o-mini", "a prompt")

    assert res.allowed is False and "would exceed budget" in res.reason
