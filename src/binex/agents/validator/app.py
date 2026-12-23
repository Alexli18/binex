"""FastAPI app for the validator reference agent."""

from __future__ import annotations

from binex.agents.common.app import create_agent_app
from binex.agents.common.llm_client import LLMClient
from binex.agents.common.llm_config import LLMConfig
from binex.agents.validator.agent import ValidatorAgent

_agent = ValidatorAgent(LLMClient(LLMConfig()))
app = create_agent_app("validator", lambda: _agent)
