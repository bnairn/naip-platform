"""naip-agent-kit: one tool loop for both naip-llm backends, a tool registry and an approval gate.

    from naip.agent_kit import Agent, Approvals, ToolRegistry

See naip.agent_kit.agent (the loop), naip.agent_kit.tools (the registry), naip.agent_kit.approvals (the gate)
and naip.agent_kit.testing (FakeLLM).
"""

from naip.agent_kit.agent import (
    Agent,
    AgentResult,
    CallRecord,
    Done,
    ServerToolFinished,
    ToolCallFailed,
    ToolFinished,
    ToolStarted,
)
from naip.agent_kit.approvals import Approvals, ApprovalStore, Claim, MemoryStore, Pending
from naip.agent_kit.tools import Tool, ToolRegistry

__all__ = ["Agent", "AgentResult", "ApprovalStore", "Approvals", "CallRecord", "Claim", "Done", "MemoryStore",
           "Pending", "ServerToolFinished", "Tool", "ToolCallFailed", "ToolFinished", "ToolRegistry", "ToolStarted"]
__version__ = "0.3.0"
