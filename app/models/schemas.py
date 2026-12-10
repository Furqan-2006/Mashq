"""Schemas for model replies (untrusted) and API requests."""
from typing import Literal

from pydantic import BaseModel, Field

QType = Literal["mcq", "fill_blank", "matching", "short", "word_problem", "long", "proof"]
Difficulty = Literal["easy", "medium", "hard"]


class Topic(BaseModel):
    title: str = Field(max_length=300)
    markdown: str = Field(max_length=30000)


class PageExtract(BaseModel):
    topics: list[Topic] = Field(default_factory=list, max_length=30)
    unreadable: list[str] = Field(default_factory=list, max_length=50)


class Pair(BaseModel):
    left: str = Field(max_length=500)
    right: str = Field(max_length=500)


class ExerciseItem(BaseModel):
    ref: str = Field(default="", max_length=40)
    instruction: str = Field(default="", max_length=1000)
    item: str = Field(min_length=1, max_length=2000)
    topic: str = Field(default="", max_length=300)
    page: int | None = None
    difficulty: Difficulty = "medium"


class Variant(BaseModel):
    id: int
    item: str = Field(min_length=1, max_length=2000)
    type: QType
    options: list[str] = Field(default_factory=list, max_length=6)
    correct_option: int | None = None
    answer: str = Field(default="", max_length=4000)
    answer_values: list[str] = Field(default_factory=list, max_length=10)
    solution_steps: list[str] = Field(default_factory=list, max_length=30)
    needs_figure: bool = False


class MathCheck(BaseModel):
    kind: Literal["none", "evaluate", "solve"] = "none"
    expression: str = Field(default="", max_length=300)
    variable: str = Field(default="", max_length=10)


class Solution(BaseModel):
    solvable: bool = True
    answer: str = Field(default="", max_length=4000)
    answer_values: list[str] = Field(default_factory=list, max_length=10)
    correct_option: int | None = None
    matches: list[int] = Field(default_factory=list, max_length=8)
    check: MathCheck = Field(default_factory=MathCheck)


class NumberedSolution(Solution):
    id: int


class ExtractRequest(BaseModel):
    page: int = Field(ge=1)
    force: bool = False


class PagePatch(BaseModel):
    topics: list[Topic] = Field(max_length=30)


class TopicRef(BaseModel):
    page_id: int
    index: int = Field(ge=0)


class Counts(BaseModel):
    easy: int = Field(default=0, ge=0, le=40)
    medium: int = Field(default=0, ge=0, le=40)
    hard: int = Field(default=0, ge=0, le=40)

    def total(self) -> int:
        return self.easy + self.medium + self.hard


class EstimateRequest(BaseModel):
    grade: int = Field(ge=1, le=12)
    counts: Counts
    types: list[QType] = Field(min_length=1)


class WorksheetRequest(EstimateRequest):
    title: str = Field(default="", max_length=120)
    mode: Literal["worksheet", "quiz"] = "worksheet"
    topics: list[TopicRef] = Field(min_length=1, max_length=60)


class QuestionPatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=4000)
    options: list[str] | None = Field(default=None, max_length=6)
    correct_option: int | None = None
    pairs: list[Pair] | None = Field(default=None, max_length=8)
    answer: str | None = Field(default=None, max_length=4000)
    solution_steps: list[str] | None = Field(default=None, max_length=30)
    marks: int | None = Field(default=None, ge=0, le=100)
    approved: bool | None = None
    remove_image: bool | None = None


class CropRequest(BaseModel):
    page_id: int
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)
