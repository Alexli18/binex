"""A2AAgentAdapter — communicates with A2A-compatible agents via HTTP."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import httpx

from binex.adapters.base import literal_inputs
from binex.agent_tokens import auth_headers, gateway_headers, gateway_refusal
from binex.models.agent import AgentHealth
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, CostSource, ExecutionResult
from binex.models.task import TaskNode
from binex.trace.parser import parse_trace_events

if TYPE_CHECKING:
    from binex.gateway import Gateway
    from binex.gateway.router import RoutingHints, RoutingRequest


class _A2ABase:
    """What a direct and a gateway-routed A2A adapter have in common."""

    def __init__(self, endpoint: str, routing_hints: RoutingHints | None) -> None:
        from binex.gateway.router import explicit_endpoint

        endpoint = endpoint.rstrip("/")
        self._endpoint = explicit_endpoint(endpoint) or endpoint
        self._routing_hints = routing_hints
        self._client = httpx.AsyncClient()

    @staticmethod
    def _payload_artifacts(
        task: TaskNode, input_artifacts: list[Artifact],
    ) -> list[dict[str, Any]]:
        """What the agent gets to work on: the upstream outputs, then the values
        of the node's own ``inputs`` as one more artifact (#267)."""
        artifacts = [
            {"id": a.id, "type": a.type, "content": a.content} for a in input_artifacts
        ]
        inputs = literal_inputs(task)
        if inputs:
            artifacts.append({"id": f"{task.id}_inputs", "type": "inputs", "content": inputs})
        return artifacts

    def _limit_s(self, task: TaskNode) -> float:
        """How long one request may take: ``routing.timeout_ms``, else the node's
        deadline, else 30 s."""
        from binex.gateway.fallback import DEFAULT_TIMEOUT_S

        if self._routing_hints is not None and self._routing_hints.timeout_ms is not None:
            return self._routing_hints.timeout_ms / 1000
        if task.deadline_ms:
            # A little longer, so that the dispatcher ends it and names the deadline
            return task.deadline_ms / 1000 + 1
        return DEFAULT_TIMEOUT_S

    def _routing_request(
        self, task: TaskNode, input_artifacts: list[Artifact], trace_id: str,
    ) -> RoutingRequest:
        from binex.gateway.router import RoutingHints, RoutingRequest

        hints = self._routing_hints or RoutingHints()
        return RoutingRequest(
            agent_uri=f"a2a://{self._endpoint}",
            task_id=task.id,
            skill=task.node_id,
            system_prompt=task.system_prompt,
            trace_id=trace_id,
            artifacts=self._payload_artifacts(task, input_artifacts),
            routing=hints.model_copy(
                update={"timeout_ms": int(self._limit_s(task) * 1000)},
            ),
        )

    def _build_result(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        data: dict[str, Any],
    ) -> ExecutionResult:
        """Build an ExecutionResult from raw response data."""
        artifacts = [
            Artifact(
                id=f"art_{uuid.uuid4().hex[:12]}",
                run_id=task.run_id,
                type=art_data.get("type", "unknown"),
                content=art_data.get("content"),
                lineage=Lineage(
                    produced_by=task.node_id,
                    derived_from=[a.id for a in input_artifacts],
                ),
            )
            for art_data in data.get("artifacts", [])
        ]

        # Extract optional cost from response
        reported_cost = data.get("cost")
        if reported_cost is not None:
            source: CostSource = "agent_report"
            cost_amount = float(reported_cost)
        else:
            source = "unknown"
            cost_amount = 0.0

        cost_record = CostRecord(
            id=f"cost_{uuid.uuid4().hex[:12]}",
            run_id=task.run_id,
            task_id=task.node_id,
            cost=cost_amount,
            source=source,
        )

        # Parse binex-trace events from stderr field (if present)
        trace_events: list[dict[str, Any]] = []
        stderr_lines = data.get("stderr")
        if stderr_lines:
            if isinstance(stderr_lines, str):
                stderr_lines = stderr_lines.splitlines()
            trace_events = parse_trace_events(stderr_lines)

        result = ExecutionResult(artifacts=artifacts, cost=cost_record)
        result._trace_events = trace_events  # type: ignore[attr-defined]
        return result

    async def _probe(self, base_url: str) -> AgentHealth:
        try:
            response = await self._client.get(
                f"{base_url}/health",
                timeout=5.0,
            )
            if response.status_code == 200:
                return AgentHealth.ALIVE
            return AgentHealth.DEGRADED
        except Exception:
            return AgentHealth.DOWN

    async def close(self) -> None:
        await self._client.aclose()


def _error_text(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"])
    except (ValueError, KeyError, TypeError):
        return f"HTTP {response.status_code}"


class A2AAgentAdapter(_A2ABase):
    """Adapter for remote A2A-compatible agents.

    When *gateway* is provided, ``execute()`` routes through the gateway
    instead of making a direct HTTP call.  When *gateway* is ``None``
    (the default), the original direct-HTTP behaviour is preserved.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        gateway: Gateway | None = None,
        routing_hints: RoutingHints | None = None,
    ) -> None:
        super().__init__(endpoint, routing_hints)
        self._gateway = gateway
        self._auth_headers = auth_headers(self._endpoint)

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        # ── Gateway-routed path ──────────────────────────────────────
        if self._gateway is not None:
            req = self._routing_request(task, input_artifacts, trace_id)
            gw_result = await self._gateway.route(req)
            data = {
                "artifacts": gw_result.artifacts,
                "cost": gw_result.cost,
            }
            return self._build_result(task, input_artifacts, data)

        # ── Direct HTTP path (original behaviour) ────────────────────
        payload = {
            "task_id": task.id,
            "skill": task.node_id,
            "system_prompt": task.system_prompt,
            "trace_id": trace_id,
            "artifacts": self._payload_artifacts(task, input_artifacts),
        }

        if "://" not in self._endpoint:
            raise ValueError(
                f"'a2a://{self._endpoint}' names a capability, which needs a gateway "
                "(gateway.yaml or --gateway). The address of an agent has a port: "
                "a2a://localhost:8001 or a2a://https://agent.example.com"
            )
        limit_s = self._limit_s(task)
        try:
            response = await self._client.post(
                f"{self._endpoint}/execute",
                json=payload,
                headers=self._auth_headers,
                timeout=limit_s,
            )
        except httpx.TimeoutException as exc:
            from binex.gateway.fallback import describe_failure

            raise type(exc)(
                f"{self._endpoint}: {describe_failure(exc, limit_s)}", request=exc.request,
            ) from exc
        response.raise_for_status()
        data = response.json()

        return self._build_result(task, input_artifacts, data)

    async def cancel(self, task_id: str) -> None:
        await self._client.post(
            f"{self._endpoint}/cancel",
            json={"task_id": task_id},
            headers=self._auth_headers,
            timeout=10.0,
        )

    async def health(self) -> AgentHealth:
        return await self._probe(self._endpoint)


class A2AExternalGatewayAdapter(_A2ABase):
    """Adapter that routes A2A requests through an external standalone gateway.

    Instead of embedding a Gateway instance, this adapter sends requests to
    a running gateway server via ``POST /route``.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        gateway_url: str,
        routing_hints: RoutingHints | None = None,
    ) -> None:
        super().__init__(endpoint, routing_hints)
        self._gateway_url = gateway_url.rstrip("/")

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        req = self._routing_request(task, input_artifacts, trace_id)
        response = await self._client.post(
            f"{self._gateway_url}/route",
            json=req.model_dump(),
            headers=gateway_headers(),
            # The gateway limits every attempt itself and may make several
            timeout=httpx.Timeout(None, connect=10.0),
        )
        # The gateway's own answer: a 401 from an agent arrives as 502.
        if response.status_code == 401:
            raise PermissionError(gateway_refusal(self._gateway_url))
        if response.status_code in (404, 502):
            raise RuntimeError(f"Gateway at {self._gateway_url}: {_error_text(response)}")
        response.raise_for_status()
        data = response.json()

        return self._build_result(task, input_artifacts, data)

    async def cancel(self, task_id: str) -> None:
        """Cancel is not supported through external gateway."""
        pass

    async def health(self) -> AgentHealth:
        return await self._probe(self._gateway_url)
