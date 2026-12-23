"""FastAPI app for the planner reference agent."""

from __future__ import annotations

from binex.agents.common.app import create_agent_app
from binex.agents.common.llm_client import LLMClient
from binex.agents.common.llm_config import LLMConfig
from binex.agents.planner.agent import PlannerAgent

_agent = PlannerAgent(LLMClient(LLMConfig()))
app = create_agent_app("planner", lambda: _agent)
