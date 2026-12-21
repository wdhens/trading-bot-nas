"""CrewAI tools for the Agent Data Desk feeds."""
from typing import Optional

from agent_data_desk import DataDeskClient, get_functions
from crewai.tools import BaseTool, tool

__all__ = ["DataDeskClient", "get_tools"]


def get_tools(client: Optional[DataDeskClient] = None) -> list[BaseTool]:
    """Return the tools. They share one client, and so one budget (default: $0.05 per call, $1 in total)."""
    desk = client or DataDeskClient(source="crewai")
    return [tool(function.__name__)(function) for function in get_functions(desk)]
