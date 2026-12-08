from unittest.mock import AsyncMock, MagicMock

import pytest

from forgeai.agent.nodes import create_planner_node, create_researcher_node
from forgeai.agent.researcher_schema import (
    ResearchFinding,
    ResearchResponse,
)
from forgeai.agent.schemas import PlanResponse
from forgeai.llm.exceptions import LLMConnectionError


@pytest.fixture
def mock_researcher_agent():
    return MagicMock()


@pytest.fixture
def researcher_node(mock_researcher_agent):
    return create_researcher_node(mock_researcher_agent)


@pytest.fixture
def valid_plan():
    return PlanResponse(
        objective="Investigate the authentication failure.",
        steps=[
            {
                "step_number": 1,
                "title": "Inspect authentication",
                "description": "Inspect the authentication endpoint and service.",
                "expected_output": "Authentication flow findings.",
            }
        ],
        success_criteria=["Identify the cause of the authentication failure."],
    )


@pytest.fixture
def valid_research():
    return ResearchResponse(
        summary="The login function delegates authentication to another function.",
        findings=[
            ResearchFinding(
                file_path="src/auth.py",
                evidence="user = authenticate(username, password)",
                observation="The login function delegates credential verification.",
                relevance="The delegated function is relevant to the reported login failure.",
            )
        ],
        files_inspected=["src/auth.py"],
        root_cause_hypothesis=(
            "The authentication failure may originate in the delegated "
            "credential verification function."
        ),
        confidence="medium",
        remaining_questions=[],
    )


@pytest.fixture
def valid_state(valid_plan):
    return {
        "task_id": "task-123",
        "task_description": "Investigate the login failure.",
        "repository_url": "https://github.com/example/repository",
        "repository_context_files": [
            {
                "file_path": "src/auth.py",
                "content": "user = authenticate(username, password)",
            }
        ],
        "plan": valid_plan.model_dump(mode="json"),
        "status": "plan_created",
    }


def test_researcher_node_stores_research(
    researcher_node,
    mock_researcher_agent,
    valid_state,
    valid_plan,
    valid_research,
):
    mock_researcher_agent.research.return_value = valid_research

    result = researcher_node(valid_state)

    assert result["status"] == "research_completed"
    assert result["research"] == valid_research.model_dump(mode="json")
    assert result["error"] == ""

    mock_researcher_agent.research.assert_called_once_with(
        task_description=valid_state["task_description"],
        plan=valid_plan,
        repository_context_files=valid_state["repository_context_files"],
    )


def test_researcher_node_skips_failed_workflow(
    researcher_node,
    mock_researcher_agent,
    valid_state,
):
    valid_state["status"] = "failed"

    result = researcher_node(valid_state)

    assert result == {}
    mock_researcher_agent.research.assert_not_called()


def test_researcher_node_fails_when_plan_is_missing(
    researcher_node,
    mock_researcher_agent,
    valid_state,
):
    valid_state.pop("plan")

    result = researcher_node(valid_state)

    assert result["status"] == "failed"
    assert "no plan" in result["error"].lower()
    mock_researcher_agent.research.assert_not_called()


def test_researcher_node_fails_when_repository_context_is_missing(
    researcher_node,
    mock_researcher_agent,
    valid_state,
):
    valid_state["repository_context_files"] = []

    result = researcher_node(valid_state)

    assert result["status"] == "failed"
    assert "repository context" in result["error"].lower()
    mock_researcher_agent.research.assert_not_called()


def test_researcher_node_handles_llm_error(
    researcher_node,
    mock_researcher_agent,
    valid_state,
):
    mock_researcher_agent.research.side_effect = LLMConnectionError("LLM connection failed.")

    result = researcher_node(valid_state)

    assert result["status"] == "failed"
    assert "LLM connection failed" in result["error"]


def test_researcher_node_rejects_invalid_plan(
    researcher_node,
    mock_researcher_agent,
    valid_state,
):
    valid_state["plan"] = {"invalid": "plan"}

    result = researcher_node(valid_state)

    assert result["status"] == "failed"
    mock_researcher_agent.research.assert_not_called()



@pytest.mark.asyncio
async def test_researcher_node_skips_mcp_for_repository_only_task(
    mock_researcher_agent,
    valid_state,
    valid_research,
):
    mcp_service = MagicMock()

    mock_researcher_agent.research.return_value = valid_research

    node = create_researcher_node(
        researcher_agent=mock_researcher_agent,
        mcp_research_service=mcp_service,
    )

    result = await node(valid_state)

    assert result["status"] == "research_completed"
    assert result["research"] == valid_research.model_dump(mode="json")

    mock_researcher_agent.research.assert_called_once()
    mock_researcher_agent.research_with_mcp.assert_not_called()
    mcp_service.research.assert_not_called()


@pytest.mark.asyncio
async def test_researcher_node_uses_mcp_for_external_research(
    mock_researcher_agent,
    valid_state,
    valid_plan,
    valid_research,
):
    from forgeai.application.mcp.mcp_research_service import (
        MCPResearchService,
    )

    valid_state["plan"] = valid_plan.model_copy(
        update={"requires_external_research": True}
    ).model_dump(mode="json")

    mcp_service = MagicMock(spec=MCPResearchService)

    mock_researcher_agent.research_with_mcp = AsyncMock(
        return_value=valid_research
    )

    node = create_researcher_node(
        researcher_agent=mock_researcher_agent,
        mcp_research_service=mcp_service,
    )

    result = await node(valid_state)

    assert result["status"] == "research_completed"
    assert result["research"] == valid_research.model_dump(mode="json")

    mock_researcher_agent.research.assert_not_called()
    mock_researcher_agent.research_with_mcp.assert_awaited_once()

    call_arguments = mock_researcher_agent.research_with_mcp.call_args.kwargs

    assert call_arguments["mcp_research_service"] is mcp_service
    assert call_arguments["plan"].requires_external_research is True


@pytest.mark.asyncio
async def test_mcp_researcher_node_skips_failed_workflow(
    mock_researcher_agent,
    valid_state,
):
    valid_state["status"] = "failed"

    node = create_researcher_node(
        researcher_agent=mock_researcher_agent,
        mcp_research_service=MagicMock(),
    )

    result = await node(valid_state)

    assert result == {}
    mock_researcher_agent.research.assert_not_called()
    mock_researcher_agent.research_with_mcp.assert_not_called()



def test_planner_node_limits_repository_context(valid_plan):
    planner_agent = MagicMock()
    planner_agent.generate_plan.return_value = valid_plan

    node = create_planner_node(planner_agent)

    original_content = "A" * 5_000
    state = {
        "task_description": "Fix the authentication bug.",
        "repository_context_files": [
            {
                "file_path": "src/auth.py",
                "content": original_content,
            }
        ],
        "repository_context_status": "available",
        "repository_context_bytes": 5_000,
    }

    result = node(state)

    assert result["status"] == "plan_created"

    planner_context = (
        planner_agent.generate_plan.call_args.kwargs["repository_context"]
    )

    assert len("A" * 1) == 1
    assert planner_context.count("A") == 2_000
    assert "File content truncated" in planner_context

    # The original shared graph state must remain unchanged.
    assert state["repository_context_files"][0]["content"] == original_content


def test_planner_node_respects_total_context_limit(valid_plan):
    planner_agent = MagicMock()
    planner_agent.generate_plan.return_value = valid_plan

    node = create_planner_node(planner_agent)

    state = {
        "task_description": "Inspect the repository.",
        "repository_context_files": [
            {
                "file_path": f"src/file_{index}.py",
                "content": "A" * 2_000,
            }
            for index in range(10)
        ],
        "repository_context_status": "available",
        "repository_context_bytes": 20_000,
    }

    node(state)

    planner_context = (
        planner_agent.generate_plan.call_args.kwargs["repository_context"]
    )

    assert planner_context.count("A") == 8_000


def test_planner_node_skips_failed_workflow(valid_plan):
    planner_agent = MagicMock()
    node = create_planner_node(planner_agent)

    result = node({
        "status": "failed",
        "task_description": "Fix a bug.",
        "repository_context_files": [],
    })

    assert result == {}
    planner_agent.generate_plan.assert_not_called()
