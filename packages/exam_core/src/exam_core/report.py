"""The import report: every problem in one list, as sheet / row / column / message."""

from pydantic import BaseModel, ConfigDict

from exam_core.enums import IssueCode, IssueSeverity


class Issue(BaseModel):
    model_config = ConfigDict(frozen=True)

    severity: IssueSeverity
    code: IssueCode
    message: str
    sheet: str | None = None
    row: int | None = None  # 1-based, as Excel shows it
    column: str | None = None  # header text, as the doctor sees it
    column_letter: str | None = None

    def location(self) -> str:
        parts = [p for p in (self.sheet, self.row and f"row {self.row}", self.column) if p]
        return " / ".join(str(p) for p in parts) or "file"
