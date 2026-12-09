import ast
import difflib
import hashlib
import re
from dataclasses import dataclass, field

from forgeai.agent.coder_schema import CodeChange, CoderResponse
from forgeai.execution.exceptions import PatchValidationError
from forgeai.execution.patch_builder import PatchBuilder
from forgeai.execution.patch_validator import PatchValidator
from forgeai.services.repository_context_result import RepositoryContextResult

_HUNK_HEADER_RE = re.compile(r"^@@\s*-(\d+)(?:,\d+)?\s*\+(\d+)(?:,\d+)?\s*@@(.*)$")


class PatchPreparationError(Exception):
    """Raised when a proposed patch cannot be safely prepared."""


@dataclass(frozen=True)
class PatchPreparationResult:
    """Contains a validated patch ready for human approval."""

    patch: str
    patch_sha256: str
    changed_files: list[str]
    summary: str
    tests_to_run: list[str]
    risks: list[str]
    normalized_changes: list[CodeChange] = field(default_factory=list)


class PatchPreparationService:
    """Validates and fingerprints proposed repository changes."""

    def __init__(self, patch_validator: PatchValidator) -> None:
        self.patch_validator = patch_validator

    @staticmethod
    def _has_effective_changes(diff_text: str) -> bool:
        for line in diff_text.splitlines():
            if line.startswith(("+++ ", "--- ")):
                continue
            if line.startswith(("+", "-")):
                return True
        return False

    @staticmethod
    def _sanitize_python_candidate(code: str) -> str:
        """Trim trailing syntax-error lines if earlier lines form valid Python."""
        lines = code.splitlines()
        while lines:
            candidate = "\n".join(lines) + "\n"
            try:
                ast.parse(candidate)
                return candidate
            except SyntaxError as exc:
                if exc.lineno and 1 < exc.lineno <= len(lines):
                    lines = lines[: exc.lineno - 1]
                    continue
                break
        return code if code.endswith("\n") else code + "\n"

    @classmethod
    def _recount_hunks(cls, body_lines: list[str]) -> list[str]:
        """Recalculate `@@ -old_start,old_count +new_start,new_count @@` headers."""
        hunks: list[tuple[str, list[str]]] = []
        current_header: str | None = None
        current_lines: list[str] = []

        for line in body_lines:
            if line.startswith("@@"):
                if current_header is not None:
                    hunks.append((current_header, current_lines))
                current_header = line
                current_lines = []
            elif current_header is not None:
                current_lines.append(line)

        if current_header is not None:
            hunks.append((current_header, current_lines))

        rebuilt: list[str] = []
        for header, lines in hunks:
            if not lines:
                rebuilt.append(header)
                continue

            normalized_body: list[str] = []
            old_count = 0
            new_count = 0

            for line in lines:
                if line.startswith("+"):
                    new_count += 1
                    normalized_body.append(line)
                elif line.startswith("-"):
                    old_count += 1
                    normalized_body.append(line)
                else:
                    ctx = line if line.startswith(" ") else f" {line}"
                    old_count += 1
                    new_count += 1
                    normalized_body.append(ctx)

            match = _HUNK_HEADER_RE.match(header.strip())
            if match:
                old_start = int(match.group(1))
                new_start = int(match.group(2))
                trailing = match.group(3)
                if old_count == 0:
                    old_start = 0
                if new_count == 0:
                    new_start = 0
                fixed_header = (
                    f"@@ -{old_start},{old_count} +{new_start},{new_count} @@{trailing}"
                )
            else:
                fixed_header = header

            rebuilt.append(fixed_header)
            rebuilt.extend(normalized_body)

        return rebuilt

    @classmethod
    def _synthesize_unified_diff(
        cls,
        change: CodeChange,
        raw_lines: list[str],
        original_content: str | None,
    ) -> str | None:
        """Build a valid unified diff when the LLM omitted `@@` hunk headers."""
        body_lines = [
            line
            for line in raw_lines
            if not line.startswith(("--- ", "+++ ", "diff --git ", "index "))
        ]
        if not body_lines:
            return None

        has_plus = any(line.startswith("+") for line in body_lines)
        reconstructed: list[str] = []
        for line in body_lines:
            if line.startswith("-"):
                continue
            if has_plus:
                reconstructed.append(line[1:] if line.startswith("+") else line)
            else:
                reconstructed.append(line)

        new_code = "\n".join(reconstructed)
        if change.file_path.endswith(".py"):
            new_code = cls._sanitize_python_candidate(new_code)

        if change.change_type == "create":
            old_lines: list[str] = []
            fromfile = "/dev/null"
            tofile = f"b/{change.file_path}"
        elif change.change_type == "delete":
            if original_content is None:
                return None
            old_lines = original_content.splitlines()
            new_code = ""
            fromfile = f"a/{change.file_path}"
            tofile = "/dev/null"
        else:
            if original_content is None:
                return None
            old_lines = original_content.splitlines()
            fromfile = f"a/{change.file_path}"
            tofile = f"b/{change.file_path}"

        new_lines = new_code.splitlines() if new_code else []
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=fromfile,
                tofile=tofile,
                lineterm="",
            )
        )
        if not diff_lines:
            return None

        return "\n".join(diff_lines) + "\n"

    @classmethod
    def _normalize_change_diff(
        cls,
        change: CodeChange,
        original_content: str | None = None,
    ) -> CodeChange:
        """Normalize common formatting quirks in LLM-generated unified diffs."""
        raw = change.unified_diff.strip()

        if raw.startswith("```"):
            lines = raw.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw = "\n".join(lines).strip()

        lines = raw.splitlines()
        if not lines:
            return change

        hunk_index = next(
            (i for i, line in enumerate(lines) if line.startswith("@@")),
            None,
        )

        if hunk_index is None:
            synthesized = cls._synthesize_unified_diff(
                change=change,
                raw_lines=lines,
                original_content=original_content,
            )
            return change.model_copy(
                update={"unified_diff": synthesized or raw}
            )

        body_lines = list(lines[hunk_index:])
        if body_lines[0].startswith("@@") and not body_lines[0].startswith("@@ "):
            body_lines[0] = "@@ " + body_lines[0][2:].lstrip()

        body_lines = cls._recount_hunks(body_lines)

        if change.change_type == "create":
            old_header = "--- /dev/null"
            new_header = f"+++ b/{change.file_path}"
        elif change.change_type == "delete":
            old_header = f"--- a/{change.file_path}"
            new_header = "+++ /dev/null"
        else:
            old_header = f"--- a/{change.file_path}"
            new_header = f"+++ b/{change.file_path}"

        normalized_diff = "\n".join([old_header, new_header, *body_lines]) + "\n"
        return change.model_copy(update={"unified_diff": normalized_diff})

    def prepare(
        self,
        code_response: CoderResponse,
        repository_context: RepositoryContextResult,
        authorized_new_paths: set[str] | None = None,
    ) -> PatchPreparationResult:
        """Prepare a patch without applying it or modifying the repository."""

        if repository_context.status == "unavailable":
            raise PatchPreparationError(
                "Cannot prepare a patch without repository context."
            )

        authorized_new_paths = authorized_new_paths or set()

        inspected_files = {
            file.file_path: file.content
            for file in repository_context.files
        }
        inspected_paths = set(inspected_files)

        coerced_changes: list[CodeChange] = []

        for change in code_response.changes:
            if (
                change.change_type == "create"
                and change.file_path in inspected_paths
                and change.file_path not in authorized_new_paths
            ):
                change = change.model_copy(update={"change_type": "modify"})

            if change.change_type in {"modify", "delete"}:
                if change.file_path not in inspected_paths:
                    raise PatchPreparationError(
                        f"Cannot {change.change_type} "
                        f"'{change.file_path}': file was not inspected."
                    )

            elif change.change_type == "create":
                if change.file_path not in authorized_new_paths:
                    raise PatchPreparationError(
                        f"Cannot create '{change.file_path}': "
                        "path has not been explicitly authorized."
                    )

                if change.file_path in inspected_paths:
                    raise PatchPreparationError(
                        f"Cannot create '{change.file_path}': "
                        "path already exists in the inspected repository."
                    )

            coerced_changes.append(change)

        normalized_changes = [
            self._normalize_change_diff(
                change=change,
                original_content=inspected_files.get(change.file_path),
            )
            for change in coerced_changes
        ]

        for change in normalized_changes:
            if not self._has_effective_changes(change.unified_diff):
                raise PatchPreparationError(
                    f"Unified diff for '{change.file_path}' contains no additions or removals."
                )

        allowed_paths = inspected_paths | authorized_new_paths

        try:
            self.patch_validator.validate(
                changes=normalized_changes,
                allowed_paths=allowed_paths,
            )
        except PatchValidationError as exc:
            print(
                "[PATCH PREPARATION ERROR]",
                str(exc),
                [
                    {
                        "file_path": c.file_path,
                        "change_type": c.change_type,
                        "diff_preview": c.unified_diff[:300],
                    }
                    for c in normalized_changes
                ],
                flush=True,
            )
            raise PatchPreparationError(
                f"Patch validation failed: {exc}"
            ) from exc

        patch = PatchBuilder.build(normalized_changes)

        patch_sha256 = hashlib.sha256(
            patch.encode("utf-8")
        ).hexdigest()

        return PatchPreparationResult(
            patch=patch,
            patch_sha256=patch_sha256,
            changed_files=[
                change.file_path for change in normalized_changes
            ],
            normalized_changes=normalized_changes,
            summary=code_response.summary,
            tests_to_run=code_response.tests_to_run,
            risks=code_response.risks,
        )