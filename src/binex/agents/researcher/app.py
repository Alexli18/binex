"""FastAPI app for the researcher reference agent."""

from __future__ import annotations

from binex.agents.common.app import create_agent_app
from binex.agents.common.llm_client import LLMClient
from binex.agents.common.llm_config import LLMConfig
from binex.agents.researcher.agent import ResearcherAgent

_agent = ResearcherAgent(LLMClient(LLMConfig()))
app = create_agent_app("researcher", lambda: _agent)
