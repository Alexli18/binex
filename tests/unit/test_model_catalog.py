"""#159 / #158: OpenRouter prices from its public model list, and
reasoning-aware completion estimates.

One test fetches over real HTTP from a local server; the rest seed the cache.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import binex.model_catalog as catalog
from binex.cost_simulation import price_tokens

CATALOG = {"data": [
    {"id": "openai/gpt-4o-mini", "supported_parameters": ["temperature"],
     "pricing": {"prompt": "0.00000015", "completion": "0.0000006"}},
    {"id": "recursive/flint-v1.1:free", "supported_parameters": ["reasoning"],
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "deepseek/deepseek-v9", "supported_parameters": ["include_reasoning"],
     "pricing": {"prompt": "0.0000009", "completion": "0.0000015"}},
]}


@pytest.fixture(autouse=True)
def _own_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Calibration reports are stored: not in the store of whoever runs the tests."""
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "openrouter-models.json"
    monkeypatch.setattr(catalog, "cache_path", lambda: path)
    catalog.clear_memo()
    return path


def _seed(path: Path, *, age_s: float = 0.0) -> None:
    path.write_text(json.dumps({"fetched_at": time.time() - age_s, **CATALOG}))


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch):
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            body = json.dumps(CATALOG).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return None

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(catalog, "OPENROUTER_MODELS_URL",
                        f"http://127.0.0.1:{httpd.server_port}/api/v1/models")
    monkeypatch.delenv("BINEX_PRICING_OFFLINE", raising=False)
    try:
        yield hits
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_fetches_over_http_caches_and_prices(server, cache: Path) -> None:
    cost = price_tokens("openrouter/openai/gpt-4o-mini", 1_000_000, 1_000_000)
    assert cost == pytest.approx(0.15 + 0.60)
    assert len(server) == 1
    stored = json.loads(cache.read_text())
    assert "fetched_at" in stored and stored["data"][0]["id"] == "openai/gpt-4o-mini"

    catalog.clear_memo()  # a fresh process: reads the cache, no second request
    assert price_tokens("openrouter/openai/gpt-4o-mini", 1_000_000, 0) == pytest.approx(0.15)
    assert len(server) == 1


def test_a_router_has_no_price(cache: Path) -> None:
    """OpenRouter lists -1 for it; an estimate said ~$-168 (#274)."""
    router = {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}}
    cache.write_text(json.dumps({"fetched_at": time.time(), "data": [router]}))
    assert price_tokens("openrouter/openrouter/auto", 100, 100) is None


def test_stale_cache_is_refetched(server, cache: Path) -> None:
    _seed(cache, age_s=catalog.TTL_SECONDS + 60)
    price_tokens("openrouter/openai/gpt-4o-mini", 1, 1)
    assert len(server) == 1


def test_fetch_failure_falls_back_to_a_stale_cache(cache, monkeypatch) -> None:
    monkeypatch.delenv("BINEX_PRICING_OFFLINE", raising=False)
    monkeypatch.setattr(catalog, "OPENROUTER_MODELS_URL", "http://127.0.0.1:9/nothing")
    _seed(cache, age_s=catalog.TTL_SECONDS * 10)
    assert price_tokens("openrouter/openai/gpt-4o-mini", 1_000_000, 0) == pytest.approx(0.15)


def test_fetch_failure_without_cache_is_unpriced(cache, monkeypatch) -> None:
    monkeypatch.delenv("BINEX_PRICING_OFFLINE", raising=False)
    monkeypatch.setattr(catalog, "OPENROUTER_MODELS_URL", "http://127.0.0.1:9/nothing")
    assert price_tokens("openrouter/openai/gpt-4o-mini", 1, 1) is None
    assert not cache.exists()


def test_offline_uses_cache_but_never_fetches(server, cache, monkeypatch) -> None:
    monkeypatch.setenv("BINEX_PRICING_OFFLINE", "1")
    assert price_tokens("openrouter/openai/gpt-4o-mini", 1, 1) is None  # nothing cached
    _seed(cache, age_s=catalog.TTL_SECONDS * 10)  # stale, still used offline
    catalog.clear_memo()
    assert price_tokens("openrouter/openai/gpt-4o-mini", 1_000_000, 0) == pytest.approx(0.15)
    assert server == []


def test_only_openrouter_models_are_looked_up(server, cache) -> None:
    assert price_tokens("no-such-provider/model", 1, 1) is None
    assert price_tokens("gpt-4o-mini", 1_000_000, 0) is not None  # litellm knows it
    assert server == []


def test_unknown_openrouter_model_is_unpriced(cache) -> None:
    _seed(cache)
    assert price_tokens("openrouter/nobody/nothing", 1, 1) is None


def test_free_model_is_priced_zero_not_unknown(cache) -> None:
    _seed(cache)
    assert price_tokens("openrouter/recursive/flint-v1.1:free", 1000, 1000) == 0.0


@pytest.mark.parametrize("model, reasoning", [
    ("o3-mini", True),                                   # litellm knows it
    ("gpt-4o-mini", False),
    ("openrouter/recursive/flint-v1.1:free", True),      # catalog: "reasoning"
    ("openrouter/deepseek/deepseek-v9", True),           # catalog: "include_reasoning"
    ("openrouter/openai/gpt-4o-mini", False),
    ("openrouter/nobody/nothing", False),
])
def test_is_reasoning_model(cache, model: str, reasoning: bool) -> None:
    _seed(cache)
    assert catalog.is_reasoning_model(model) is reasoning


def test_completion_estimate_is_reasoning_aware(cache) -> None:
    _seed(cache)
    assert catalog.expected_completion_tokens("gpt-4o-mini", 80) == 80
    assert catalog.expected_completion_tokens(
        "openrouter/recursive/flint-v1.1:free", 80,
    ) == catalog.REASONING_COMPLETION_TOKENS == 4096


def test_judge_estimate_uses_the_reasoning_budget(cache) -> None:
    from binex.eval.judge_ledger import estimate_judge_cost

    _seed(cache)
    model = "openrouter/deepseek/deepseek-v9"
    est = estimate_judge_cost(model, "x")
    assert est is not None
    assert est >= price_tokens(model, 0, catalog.REASONING_COMPLETION_TOKENS)


def test_semantic_estimate_flags_reasoning(cache) -> None:
    from binex.trace.semantic_judge import estimate_cost

    _seed(cache)
    est = estimate_cost([("n", "a", "b")], "openrouter/recursive/flint-v1.1:free")
    assert est.reasoning is True
    assert est.completion_tokens == catalog.REASONING_COMPLETION_TOKENS
    plain = estimate_cost([("n", "a", "b")], "gpt-4o-mini")
    assert plain.reasoning is False and plain.completion_tokens == 160


def test_cli_estimate_line_names_a_reasoning_model(cache, monkeypatch) -> None:
    from click.testing import CliRunner

    from binex.cli.diff import diff_cmd
    from tests.unit.trace.test_semantic_diff import _full_diff

    _seed(cache)

    async def fake_run_diff(a: str, b: str) -> dict:
        return _full_diff()

    monkeypatch.setattr("binex.cli.diff._run_diff", fake_run_diff)
    result = CliRunner().invoke(diff_cmd, [
        "run_a", "run_b", "--semantic", "--no-rich",
        "--semantic-model", "openrouter/recursive/flint-v1.1:free",
    ], input="n\n")
    assert "on 'openrouter/recursive/flint-v1.1:free' (reasoning model)" in result.output
    assert "estimated cost ~$0.0000" in result.output  # free model: priced, not unknown



def test_calibration_estimate_is_reasoning_aware(cache, tmp_path) -> None:
    """Follow-up for #164: `eval calibrate` budgets a reasoning judge like the others."""
    from binex.eval.calibration import estimate, load_calibration_set

    _seed(cache)
    path = tmp_path / "cal.yaml"
    path.write_text(
        "name: c\njudge:\n  judge: polite\n"
        "  judge_model: openrouter/recursive/flint-v1.1:free\n"
        "items:\n  - {id: a, output: hi, label: pass}\n  - {id: b, output: yo, label: fail}\n"
    )
    cal = load_calibration_set(path)
    est = estimate(cal, cal.items)
    assert est["reasoning"] is True
    assert est["completion_tokens"] == 2 * catalog.REASONING_COMPLETION_TOKENS
    assert est["cost"] == 0.0


def test_calibrate_cli_line_names_a_reasoning_model(cache, tmp_path) -> None:
    from click.testing import CliRunner

    from binex.cli.main import cli

    _seed(cache)
    path = tmp_path / "cal.yaml"
    path.write_text(
        "name: c\njudge:\n  judge: polite\n"
        "  judge_model: openrouter/recursive/flint-v1.1:free\n"
        "items:\n  - {id: a, output: hi, label: pass}\n"
    )
    result = CliRunner().invoke(cli, ["eval", "calibrate", str(path)], input="n\n")
    assert "on 'openrouter/recursive/flint-v1.1:free' (reasoning model)" in result.output
