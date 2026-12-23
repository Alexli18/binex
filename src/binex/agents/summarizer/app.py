"""FastAPI app for the summarizer reference agent."""

from __future__ import annotations

from binex.agents.common.app import create_agent_app
from binex.agents.common.llm_client import LLMClient
from binex.agents.common.llm_config import LLMConfig
from binex.agents.summarizer.agent import SummarizerAgent

_agent = SummarizerAgent(LLMClient(LLMConfig()))
app = create_agent_app("summarizer", lambda: _agent)
