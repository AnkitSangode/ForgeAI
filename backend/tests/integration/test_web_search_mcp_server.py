
import asyncio
import sys

from forgeai.infrastructure.mcp import MCPClientManager, MCPServerConfig


async def test_web_search_mcp_server_discovers_tools():
    manager = MCPClientManager()

    config = MCPServerConfig(
        name="web_search",
        command=sys.executable,
        args=(
            "-m",
            "forgeai.infrastructure.mcp.servers.web_search_server",
        ),
    )

    try:
        async with asyncio.timeout(30):
            await manager.connect(config)

        assert manager.is_connected("web_search")

        async with asyncio.timeout(30):
            tools = await manager.list_tools("web_search")

        tool_names = {tool.name for tool in tools}

        assert "search_web" in tool_names

        search_tool = next(
            tool for tool in tools
            if tool.name == "search_web"
        )

        assert search_tool.inputSchema is not None

    finally:
        await manager.disconnect_all()


import json
from unittest.mock import MagicMock, patch

import pytest

from forgeai.infrastructure.mcp.servers.web_search_server import search_web


def test_search_web_returns_normalized_results():
    fake_results = [
        {
            "title": "Python Documentation",
            "href": "https://docs.python.org/",
            "body": "Official Python documentation.",
        },
        {
            "title": "Python Tutorial",
            "href": "https://docs.python.org/tutorial/",
            "body": "Python tutorial for beginners.",
        },
    ]

    fake_ddgs = MagicMock()
    fake_ddgs.text.return_value = fake_results

    with patch(
        "forgeai.infrastructure.mcp.servers.web_search_server.DDGS",
        return_value=fake_ddgs,
    ):
        response = search_web(
            query="Python official documentation",
            max_results=2,
        )

    payload = json.loads(response)

    assert payload["provider"] == "DuckDuckGo"
    assert payload["query"] == "Python official documentation"
    assert payload["returned_results"] == 2
    assert payload["results"] == [
        {
            "title": "Python Documentation",
            "url": "https://docs.python.org/",
            "snippet": "Official Python documentation.",
        },
        {
            "title": "Python Tutorial",
            "url": "https://docs.python.org/tutorial/",
            "snippet": "Python tutorial for beginners.",
        },
    ]

    fake_ddgs.text.assert_called_once_with(
        "Python official documentation",
        max_results=2,
    )


@pytest.mark.parametrize(
    ("query", "max_results", "message"),
    [
        ("", 5, "Search query cannot be empty"),
        ("   ", 5, "Search query cannot be empty"),
        ("Python", 0, "max_results must be between"),
        ("Python", 11, "max_results must be between"),
        ("Python", True, "max_results must be an integer"),
    ],
)
def test_search_web_rejects_invalid_input(
    query,
    max_results,
    message,
):
    with pytest.raises(ValueError, match=message):
        search_web(query=query, max_results=max_results)


def test_search_web_rejects_query_exceeding_maximum_length():
    query = "a" * 501

    with pytest.raises(
        ValueError,
        match="cannot exceed 500 characters",
    ):
        search_web(query=query)


def test_search_web_handles_provider_failure():
    fake_ddgs = MagicMock()
    fake_ddgs.text.side_effect = RuntimeError("Provider unavailable")

    with patch(
        "forgeai.infrastructure.mcp.servers.web_search_server.DDGS",
        return_value=fake_ddgs,
    ), pytest.raises(
        RuntimeError,
        match="Web search provider failed",
    ):
        search_web(query="Python documentation")
