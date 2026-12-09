from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class CodeChange(BaseModel):
    file_path: str = Field(min_length=1, max_length=500)
    change_type: Literal["create", "modify", "delete"]
    unified_diff: str = Field(min_length=1, max_length=8000)
    explanation: str = Field(min_length=10, max_length=500)

    @model_validator(mode="after")
    def validate_change(self):
        if not self.file_path.strip():
            raise ValueError("File path cannot be blank.")

        if not self.unified_diff.strip():
            raise ValueError("Unified diff cannot be blank.")

        if not self.explanation.strip():
            raise ValueError("Explanation cannot be blank.")

        return self


class CoderResponse(BaseModel):
    summary: str = Field(min_length=10, max_length=500)
    changes: list[CodeChange] = Field(min_length=1, max_length=5)
    tests_to_run: list[str] = Field(default_factory=list, max_length=5)
    risks: list[str] = Field(default_factory=list, max_length=5)

    @model_validator(mode="before")
    @classmethod
    def normalize_coder_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        normalized = dict(data)

        if isinstance(normalized.get("changes"), list):
            seen: set[str] = set()
            deduped = []
            for change in normalized["changes"]:
                if isinstance(change, dict):
                    fp = change.get("file_path")
                    if isinstance(fp, str) and fp.strip():
                        if fp in seen:
                            continue
                        seen.add(fp)
                deduped.append(change)
            normalized["changes"] = deduped[:5]

        if isinstance(normalized.get("tests_to_run"), list):
            normalized["tests_to_run"] = [
                t.strip()
                for t in normalized["tests_to_run"]
                if isinstance(t, str) and t.strip()
            ][:5]

        if isinstance(normalized.get("risks"), list):
            normalized["risks"] = [
                r.strip()
                for r in normalized["risks"]
                if isinstance(r, str) and r.strip()
            ][:5]

        return normalized

    @model_validator(mode="after")
    def validate_response(self):
        file_paths = [change.file_path for change in self.changes]

        if len(file_paths) != len(set(file_paths)):
            raise ValueError("Each file can only have one proposed change.")

        if any(not test.strip() for test in self.tests_to_run):
            raise ValueError("Test paths cannot be blank.")

        if any(not risk.strip() for risk in self.risks):
            raise ValueError("Risks cannot be blank.")

        return self