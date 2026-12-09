import asyncio
import posixpath
import re

from forgeai.agent.coder import CoderAgent
from forgeai.agent.coder_schema import CoderResponse
from forgeai.agent.planner import PlannerAgent
from forgeai.agent.researcher import ResearcherAgent
from forgeai.agent.researcher_schema import ResearchResponse
from forgeai.agent.reviewer import ReviewerAgent
from forgeai.agent.schemas import PlanResponse
from forgeai.agent.state import ForgeAgentState
from forgeai.application.mcp.mcp_execution_budget import (
    MCPToolExecutionBudget,
)
from forgeai.application.mcp.mcp_research_service import (
    MCPResearchService,
)
from forgeai.application.patch_preparation_service import (
    PatchPreparationError,
)
from forgeai.application.repository_clone_service import (
    RepositoryCloneService,
)
from forgeai.execution.sandbox.base import (
    SandboxProvider,
    SandboxSession,
)
from forgeai.llm.exceptions import LLMError
from forgeai.services.repository_context_builder import (
    RepositoryContextBuilder,
)
from forgeai.services.repository_context_result import (
    RepositoryContextResult,
    RepositoryFileContext,
)
from forgeai.services.repository_inspector import (
    SandboxRepositoryInspector,
)
from forgeai.services.sandbox_repository_file_reader import (
    SandboxRepositoryFileReader,
)
from forgeai.services.session_bound_repository_file_reader import (
    SessionBoundRepositoryFileReader,
)


def _prioritize_repository_files(
    repository_files: list[str],
    task_description: str,
) -> list[str]:
    """Order repository files so task-referenced and sibling files are read first."""

    if not repository_files or not task_description:
        return repository_files

    description_lower = task_description.lower().replace("\\", "/")

    # Identify files explicitly mentioned in the task description and their directories.
    mentioned_dirs: set[str] = set()
    for file_path in repository_files:
        normalized = file_path.replace("\\", "/").lower()
        if normalized in description_lower:
            parent_dir = posixpath.dirname(normalized)
            if parent_dir:
                mentioned_dirs.add(parent_dir)

    # Extract meaningful tokens (e.g., BUG-001, safe_divide, solution.py).
    tokens = {
        token
        for token in re.findall(r"[a-z0-9_.-]{4,}", description_lower)
        if token not in {"this", "that", "with", "from", "when", "must", "return", "file", "task", "main"}
    }

    def sort_key(item: tuple[int, str]) -> tuple[int, int]:
        index, file_path = item
        normalized = file_path.replace("\\", "/").lower()

        if normalized in description_lower:
            return (0, index)

        if any(
            normalized.startswith(f"{directory}/")
            for directory in mentioned_dirs
        ):
            return (1, index)

        if any(token in normalized for token in tokens):
            return (2, index)

        return (3, index)

    return [
        file_path
        for _, file_path in sorted(enumerate(repository_files), key=sort_key)
    ]


def get_sandbox_session(
    state: ForgeAgentState,
    sandbox_provider: SandboxProvider,
) -> SandboxSession:
    """Reconnect to an existing sandbox using its persisted ID."""

    sandbox_id = state.get("sandbox_id")

    if not sandbox_id:
        raise ValueError("Sandbox ID is missing from the agent state.")

    return sandbox_provider.connect(sandbox_id)


def prepare_task_node(state: ForgeAgentState) -> dict:
    """Validate task input before allocating sandbox resources."""

    description = state.get("task_description", "").strip()
    repository_url = state.get("repository_url", "").strip()

    if not description:
        return {
            "status": "failed",
            "error": "Task description cannot be empty.",
        }

    if not repository_url:
        return {
            "status": "failed",
            "error": "Repository URL cannot be empty.",
        }

    return {
        "task_description": description,
        "repository_url": repository_url,
        "repository_path": "repository",
        "repository_context": (
            f"Target repository: {repository_url}\nEngineering task: {description}"
        ),
        "status": "in_progress",
        "error": "",
    }


def create_repository_clone_node(
    sandbox_provider: SandboxProvider,
):
    """Clone the target GitHub repository into the active sandbox."""

    clone_service = RepositoryCloneService(
        sandbox_provider=sandbox_provider,
    )

    def clone_repository_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        try:
            session = get_sandbox_session(
                state=state,
                sandbox_provider=sandbox_provider,
            )

            result = clone_service.clone(
                session=session,
                repository_url=state["repository_url"],
            )

            return {
                "repository_name": result.repository_name,
                "repository_path": result.repository_path,
                "repository_commit_sha": result.commit_sha,
                "repository_remote_url": result.remote_url,
                "status": "repository_cloned",
                "error": "",
            }

        except (LLMError, ValueError, OSError, RuntimeError) as error:
            return {
                "status": "failed",
                "error": f"Repository cloning failed: {error}",
            }

    return clone_repository_node


def create_repository_inspection_node(
    sandbox_provider: SandboxProvider,
):
    """Inspect repository files inside the active sandbox."""

    inspector = SandboxRepositoryInspector(
        sandbox_provider=sandbox_provider,
    )

    def inspect_repository_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        try:
            session = get_sandbox_session(
                state=state,
                sandbox_provider=sandbox_provider,
            )

            result = inspector.inspect(
                session=session,
                repository_path=state.get(
                    "repository_path",
                    "repository",
                ),
            )

            if result.status == "unavailable":
                return {
                    "repository_status": result.status,
                    "repository_files": [],
                    "repository_truncated": False,
                    "status": "failed",
                    "error": (result.error or "Repository inspection failed."),
                }

            return {
                "repository_status": result.status,
                "repository_files": result.files,
                "repository_truncated": result.truncated,
                "status": "repository_inspected",
                "error": "",
            }

        except (ValueError, OSError, RuntimeError) as error:
            return {
                "status": "failed",
                "error": f"Repository inspection failed: {error}",
            }

    return inspect_repository_node


def create_repository_context_node(
    sandbox_provider: SandboxProvider,
):
    """Build bounded repository context from sandbox files."""

    sandbox_reader = SandboxRepositoryFileReader(
        sandbox_provider=sandbox_provider,
    )

    def build_context_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        try:
            session = get_sandbox_session(
                state=state,
                sandbox_provider=sandbox_provider,
            )

            repository_path = state.get(
                "repository_path",
                "repository",
            )
            repository_files = _prioritize_repository_files(
                repository_files=state.get("repository_files", []),
                task_description=state.get("task_description", ""),
            )

            session_reader = SessionBoundRepositoryFileReader(
                sandbox_reader=sandbox_reader,
                session=session,
            )

            context_builder = RepositoryContextBuilder(
                file_reader=session_reader,
            )

            result = context_builder.build(
                repository_path=repository_path,
                file_paths=repository_files,
            )

            context_files = [
                {
                    "file_path": file.file_path,
                    "content": file.content,
                    "sha256": file.sha256,
                }
                for file in result.files
            ]

            if result.status == "unavailable":
                return {
                    "repository_context_files": context_files,
                    "repository_context_status": result.status,
                    "repository_context_bytes": result.total_bytes,
                    "repository_context_skipped_files": (result.skipped_files),
                    "repository_context_errors": result.errors,
                    "status": "failed",
                    "error": (
                        result.errors[0] if result.errors else "Unable to build repository context."
                    ),
                }

            return {
                "repository_context_files": context_files,
                "repository_context_status": result.status,
                "repository_context_bytes": result.total_bytes,
                "repository_context_skipped_files": (result.skipped_files),
                "repository_context_errors": result.errors,
                "status": "context_built",
                "error": "",
            }

        except (ValueError, TypeError, OSError, RuntimeError) as error:
            return {
                "status": "failed",
                "error": (f"Repository context building failed: {error}"),
            }

    return build_context_node


def create_planner_node(planner_agent: PlannerAgent):
    """Create a LangGraph node using an injected PlannerAgent."""

    max_files = 8
    max_file_chars = 2_000
    max_total_chars = 8_000

    def planner_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        context_parts = []
        total_chars = 0
        included_files = 0

        for file in state.get("repository_context_files", []):
            if included_files >= max_files:
                break

            file_path = file.get("file_path", "unknown")
            content = file.get("content", "")

            remaining_chars = max_total_chars - total_chars

            if remaining_chars <= 0:
                break

            content_limit = min(max_file_chars, remaining_chars)
            truncated = len(content) > content_limit
            content = content[:content_limit]

            section = (
                f"FILE: {file_path}\n"
                f"CONTENT:\n{content}"
            )

            if truncated:
                section += "\n[File content truncated for Planner context.]"

            context_parts.append(section)
            total_chars += len(content)
            included_files += 1

        repository_context = "\n\n".join(context_parts)

        repository_context = (
            f"Repository context status: "
            f"{state.get('repository_context_status', 'unavailable')}\n"
            f"Repository context bytes: "
            f"{state.get('repository_context_bytes', 0)}\n"
            f"Files included for planning: {included_files}\n"
            f"Files skipped during context building: "
            f"{state.get('repository_context_skipped_files', [])}\n\n"
            f"{repository_context}"
        )

        try:
            plan = planner_agent.generate_plan(
                task_description=state["task_description"],
                repository_context=repository_context,
            )

            print(
                "[PLANNER DIAGNOSTICS]",
                {
                    "requires_external_research": plan.requires_external_research,
                    "plan_steps": len(plan.steps),
                },
            )

            return {
                "plan": plan.model_dump(mode="json"),
                "status": "plan_created",
                "error": "",
            }

        except LLMError as error:
            return {
                "status": "failed",
                "error": str(error),
            }

    return planner_node


def create_researcher_node(
    researcher_agent: ResearcherAgent,
    mcp_research_service: MCPResearchService | None = None,
    mcp_max_tool_calls: int = 10,
):
    """Create a synchronous or asynchronous Researcher node.

    When MCP is enabled, external research is performed using a
    task-scoped execution budget.

    Without MCP, the original repository-only research workflow
    remains available.
    """

    if isinstance(mcp_max_tool_calls, bool) or mcp_max_tool_calls < 1:
        raise ValueError("mcp_max_tool_calls must be at least 1.")

    def validate_research_input(state: ForgeAgentState):
        """Validate the state required by the Researcher."""

        if state.get("status") == "failed":
            return None, None

        plan_data = state.get("plan")

        if not plan_data:
            return None, {
                "status": "failed",
                "error": (
                    "Researcher cannot run because no plan is available."
                ),
            }

        repository_context_files = state.get(
            "repository_context_files",
            [],
        )

        if not repository_context_files:
            return None, {
                "status": "failed",
                "error": (
                    "Researcher cannot run because repository "
                    "context is unavailable."
                ),
            }

        try:
            plan = PlanResponse.model_validate(plan_data)
        except ValueError as error:
            return None, {
                "status": "failed",
                "error": f"Invalid research plan: {error}",
            }

        return (plan, repository_context_files), None

    if mcp_research_service is None:

        # Backward-compatible synchronous mode.
        def researcher_node(state: ForgeAgentState) -> dict:
            validated, error_result = validate_research_input(state)

            if error_result is not None:
                return error_result

            if validated is None:
                return {}

            plan, repository_context_files = validated

            try:
                research = researcher_agent.research(
                    task_description=state["task_description"],
                    plan=plan,
                    repository_context_files=repository_context_files,
                )

                return {
                    "research": research.model_dump(mode="json"),
                    "status": "research_completed",
                    "error": "",
                }

            except (LLMError, ValueError, RuntimeError, TypeError) as error:
                return {
                    "status": "failed",
                    "error": f"Researcher execution failed: {error}",
                }

        return researcher_node

    # MCP-enabled asynchronous mode.
    async def researcher_node(state: ForgeAgentState) -> dict:
        validated, error_result = validate_research_input(state)

        if error_result is not None:
            return error_result

        if validated is None:
            return {}

        plan, repository_context_files = validated

        try:
            if not plan.requires_external_research:
                # Repository-only research: keep synchronous LLM work
                # off the asynchronous event loop.
                research = await asyncio.to_thread(
                    researcher_agent.research,
                    task_description=state["task_description"],
                    plan=plan,
                    repository_context_files=repository_context_files,
                )

                return {
                    "research": research.model_dump(mode="json"),
                    "status": "research_completed",
                    "error": "",
                }

            # External research: use MCP with a task-scoped budget.
            budget = MCPToolExecutionBudget(
                max_calls=mcp_max_tool_calls,
            )

            research = await researcher_agent.research_with_mcp(
                task_description=state["task_description"],
                plan=plan,
                repository_context_files=repository_context_files,
                mcp_research_service=mcp_research_service,
                budget=budget,
            )

            return {
                "research": research.model_dump(mode="json"),
                "status": "research_completed",
                "error": "",
            }

        except (LLMError, ValueError, RuntimeError, TypeError) as error:
            return {
                "status": "failed",
                "error": f"Researcher execution failed: {error}",
            }

    return researcher_node


def create_coder_node(coder_agent: CoderAgent):
    """Create a LangGraph node for code generation and revisions."""

    def coder_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        plan_data = state.get("plan")

        if not plan_data:
            return {
                "status": "failed",
                "error": "Coder cannot run because no plan is available.",
            }

        research_data = state.get("research")

        if not research_data:
            return {
                "status": "failed",
                "error": "Coder cannot run because no research is available.",
            }

        repository_context_files = state.get(
            "repository_context_files",
            [],
        )

        if not repository_context_files:
            return {
                "status": "failed",
                "error": ("Coder cannot run because repository context is unavailable."),
            }

        try:
            plan = PlanResponse.model_validate(plan_data)
            research = ResearchResponse.model_validate(research_data)

            # Count every code generation, including the initial attempt.
            review_attempts = state.get("review_attempts", 0) + 1

            code_changes = coder_agent.generate_changes(
                task_description=state["task_description"],
                plan=plan,
                research=research,
                repository_context_files=repository_context_files,
                review_feedback=state.get("review_feedback"),
            )

            return {
                "code_changes": code_changes.model_dump(mode="json"),
                "review_attempts": review_attempts,
                "status": "code_changes_generated",
                "error": "",
            }

        except (LLMError, ValueError) as error:
            return {
                "status": "failed",
                "error": str(error),
            }

    return coder_node


def create_reviewer_node(reviewer_agent: ReviewerAgent):
    """Create a LangGraph node for reviewing generated code changes."""

    def reviewer_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        plan_data = state.get("plan")
        research_data = state.get("research")
        code_changes_data = state.get("code_changes")

        if not plan_data:
            return {
                "status": "failed",
                "error": "Reviewer cannot run because no plan is available.",
            }

        if not research_data:
            return {
                "status": "failed",
                "error": ("Reviewer cannot run because no research is available."),
            }

        if not code_changes_data:
            return {
                "status": "failed",
                "error": ("Reviewer cannot run because no code changes are available."),
            }

        repository_context_files = state.get(
            "repository_context_files",
            [],
        )

        if not repository_context_files:
            return {
                "status": "failed",
                "error": ("Reviewer cannot run because repository context is unavailable."),
            }

        try:
            plan = PlanResponse.model_validate(plan_data)
            research = ResearchResponse.model_validate(research_data)
            code_changes = CoderResponse.model_validate(code_changes_data)

            review = reviewer_agent.review(
                task_description=state["task_description"],
                plan=plan,
                research=research,
                code_changes=code_changes,
                repository_context_files=repository_context_files,
            )

            review_feedback = ""

            if review.decision == "changes_requested":
                feedback_parts = [
                    f"Review summary: {review.summary}",
                ]

                for index, finding in enumerate(review.findings, start=1):
                    feedback_parts.append(
                        f"{index}. Severity: {finding.severity}\n"
                        f"File: {finding.file_path}\n"
                        f"Issue: {finding.description}\n"
                        f"Recommendation: {finding.recommendation}"
                    )

                review_feedback = "\n\n".join(feedback_parts)

            return {
                "review": review.model_dump(mode="json"),
                "review_feedback": review_feedback,
                "status": "review_completed",
                "error": "",
            }

        except (LLMError, ValueError) as error:
            return {
                "status": "failed",
                "error": str(error),
            }

    return reviewer_node


_ALLOWED_PYTEST_FLAGS = {
    "-q",
    "-v",
    "-x",
    "--maxfail=1",
    "--disable-warnings",
    "--tb=short",
    "--strict-markers",
}
_TEST_PATH_RE = re.compile(r"^tests/[A-Za-z0-9_./-]*(?:\.py)?$")


def _normalize_tests_to_run(
    raw_commands: list[str],
    inspected_paths: set[str],
) -> list[str]:
    valid_commands: list[str] = []
    for cmd in raw_commands:
        tokens = cmd.strip().split()
        if tokens[:3] in (["uv", "run", "pytest"], ["python", "-m", "pytest"]):
            prefix, args = tokens[:3], tokens[3:]
        elif tokens[:1] == ["pytest"]:
            prefix, args = tokens[:1], tokens[1:]
        else:
            continue

        clean_args = [
            arg.replace("\\", "/")
            for arg in args
            if arg in _ALLOWED_PYTEST_FLAGS
            or (
                _TEST_PATH_RE.fullmatch(arg.replace("\\", "/"))
                and ".." not in arg.replace("\\", "/").split("/")
            )
        ]
        if any(not a.startswith("-") for a in clean_args):
            valid_commands.append(" ".join([*prefix, *clean_args]))

    if valid_commands:
        return valid_commands

    discovered_tests = sorted(
        p.replace("\\", "/")
        for p in inspected_paths
        if p.replace("\\", "/").startswith("tests/")
        and p.endswith(".py")
    )
    if discovered_tests:
        return [f"python -m pytest -q {' '.join(discovered_tests[:5])}"]

    return []


def create_patch_preparation_node(patch_preparation_service):
    """Create a node that validates and fingerprints coder-proposed changes.

    The node only prepares patch data. It never applies changes to the sandbox.
    """

    def prepare_patch_node(state: ForgeAgentState) -> dict:
        if state.get("status") == "failed":
            return {}

        code_changes_data = state.get("code_changes")
        if not code_changes_data:
            return {
                "status": "failed",
                "error": (
                    "Patch preparation cannot run because "
                    "no code changes are available."
                ),
            }

        context_data = state.get("repository_context_files")
        context_status = state.get(
            "repository_context_status",
            "unavailable",
        )

        if not context_data:
            return {
                "status": "failed",
                "error": (
                    "Patch preparation cannot run because "
                    "repository context is unavailable."
                ),
            }

        try:
            code_response = CoderResponse.model_validate(
                code_changes_data
            )

            repository_files = [
                RepositoryFileContext(
                    file_path=file["file_path"],
                    content=file["content"],
                    sha256=file["sha256"],
                )
                for file in context_data
            ]

            repository_context = RepositoryContextResult(
                status=context_status,
                files=repository_files,
                total_bytes=state.get(
                    "repository_context_bytes",
                    0,
                ),
                skipped_files=state.get(
                    "repository_context_skipped_files",
                    [],
                ),
                errors=state.get(
                    "repository_context_errors",
                    [],
                ),
            )

            authorized_new_paths = set(
                state.get("authorized_new_paths", [])
            )

            result = patch_preparation_service.prepare(
                code_response=code_response,
                repository_context=repository_context,
                authorized_new_paths=authorized_new_paths,
            )

            inspected_paths = {
                file.file_path for file in repository_files
            }
            allowed_paths = inspected_paths | authorized_new_paths

            updated_code_response = (
                code_response.model_copy(
                    update={"changes": result.normalized_changes}
                )
                if result.normalized_changes
                else code_response
            )

            return {
                "code_changes": updated_code_response.model_dump(mode="json"),
                "patch": result.patch,
                "patch_sha256": result.patch_sha256,
                "changed_files": result.changed_files,
                "allowed_paths": sorted(allowed_paths),
                "patch_summary": result.summary,
                "tests_to_run": _normalize_tests_to_run(
                    result.tests_to_run,
                    inspected_paths,
                ),
                "patch_risks": result.risks,
                "status": "patch_prepared",
                "error": "",
            }

        except PatchPreparationError as error:
            return {
                "status": "failed",
                "error": f"Patch preparation failed: {error}",
            }

        except (ValueError, TypeError, KeyError) as error:
            return {
                "status": "failed",
                "error": f"Invalid patch preparation data: {error}",
            }

    return prepare_patch_node
