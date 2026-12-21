"""LangChain tools for the Agent Data Desk feeds."""
from typing import Optional

from agent_data_desk import DataDeskClient, get_functions
from langchain_core.tools import BaseTool, StructuredTool

__all__ = ["DataDeskClient", "get_tools"]


def get_tools(client: Optional[DataDeskClient] = None) -> list[BaseTool]:
    """Return the tools. They share one client, and so one budget (default: $0.05 per call, $1 in total)."""
    desk = client or DataDeskClient(source="langchain")
    return [StructuredTool.from_function(function, parse_docstring=True) for function in get_functions(desk)]
