from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class ResearchFinding(BaseModel):
    """A finding verified against an actual repository file."""

    file_path: str = Field(min_length=1, max_length=500)
    evidence: str = Field(min_length=10, max_length=400)
    observation: str = Field(min_length=10, max_length=400)
    relevance: str = Field(min_length=10, max_length=400)

    @model_validator(mode="after")
    def validate_non_blank_fields(self):
        fields = (
            self.file_path,
            self.evidence,
            self.observation,
            self.relevance,
        )

        if any(not value.strip() for value in fields):
            raise ValueError("Research finding fields cannot be blank.")

        return self


class ExternalResearchResult(BaseModel):
    """Information obtained through external MCP tools.

    This is untrusted external context, not verified repository evidence.
    """

    content: str = Field(min_length=1, max_length=10000)
    model: str = Field(min_length=1, max_length=200)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class ResearchResponse(BaseModel):
    summary: str = Field(min_length=10, max_length=500)

    findings: list[ResearchFinding] = Field(
        min_length=1,
        max_length=3,
    )

    files_inspected: list[str] = Field(
        min_length=1,
        max_length=10,
    )

    root_cause_hypothesis: str = Field(
        min_length=10,
        max_length=500,
    )

    confidence: Literal["low", "medium", "high"]

    remaining_questions: list[str] = Field(
        default_factory=list,
        max_length=3,
    )

    external_research: ExternalResearchResult | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_research_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        normalized = dict(data)

        if isinstance(normalized.get("findings"), list):
            normalized["findings"] = normalized["findings"][:3]

        if isinstance(normalized.get("remaining_questions"), list):
            normalized["remaining_questions"] = [
                q.strip()
                for q in normalized["remaining_questions"]
                if isinstance(q, str) and q.strip()
            ][:3]

        if isinstance(normalized.get("files_inspected"), list):
            seen: set[str] = set()
            deduped: list[str] = []
            for path in normalized["files_inspected"]:
                if isinstance(path, str) and path.strip() and path not in seen:
                    seen.add(path)
                    deduped.append(path)

            if isinstance(normalized.get("findings"), list):
                for finding in normalized["findings"]:
                    if isinstance(finding, dict):
                        fp = finding.get("file_path")
                        if isinstance(fp, str) and fp.strip() and fp not in seen:
                            seen.add(fp)
                            deduped.append(fp)

            if deduped:
                normalized["files_inspected"] = deduped[:10]

        return normalized

    @model_validator(mode="after")
    def validate_research_output(self):
        if any(not path.strip() for path in self.files_inspected):
            raise ValueError("Inspected file paths cannot be blank.")

        if len(self.files_inspected) != len(set(self.files_inspected)):
            raise ValueError("Inspected file paths must be unique.")

        if any(not question.strip() for question in self.remaining_questions):
            raise ValueError("Remaining questions cannot contain blank values.")

        inspected_paths = set(self.files_inspected)

        for finding in self.findings:
            if finding.file_path not in inspected_paths:
                raise ValueError(
                    "Every finding must reference a file listed "
                    "in files_inspected."
                )

        return self