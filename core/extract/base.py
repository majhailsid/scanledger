from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PageInput:
    index: int
    lines: list[dict]  # {"text", "box", "conf"}
    ocr_conf: float
    width: int = 0
    height: int = 0
    blank: bool = False
    skip_reason: str = ""  # set when the page is left out (supplier slip, ignored form)

    @property
    def text(self) -> str:
        return "\n".join(line["text"] for line in self.lines)


@dataclass
class FieldDraft:
    value: str
    confidence: float
    page_index: int | None
    box: list[int] | None = None
    evidence: str = ""
    extractor: str = "rules"
    # Handwriting only: one {"image", "text"} per box read, for review and training.
    lines: list[dict] = field(default_factory=list)


@dataclass
class RecordDraft:
    record_type: str
    page_index: int | None
    fields: dict[str, FieldDraft] = field(default_factory=dict)
    # Extra values for fields marked "multiple" (e.g. several site addresses).
    extra: dict[str, list[FieldDraft]] = field(default_factory=dict)
