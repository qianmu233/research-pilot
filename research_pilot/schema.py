"""Explicit schemas for user inputs and research output."""
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_serializer,
    model_validator,
)

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Detail = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Query = Detail


class SubtaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: Detail
    scope: Detail
    dimensions: list[Label] = Field(min_length=1, max_length=8)
    constraints: list[Detail] = Field(max_length=4)
    queries: list[Query] = Field(min_length=1, max_length=2)


class TableAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group: Label | None = None
    date: Label | None = None
    value: Label | None = None
    period: Literal["day", "month"] = "month"


class ResearchOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_ids: list[str] = Field(default_factory=list, max_length=24)
    model_calls: int | None = Field(default=None, ge=3, le=16)
    top_k: int | None = Field(default=None, ge=1, le=5)
    rounds: int | None = Field(default=None, ge=1, le=3)
    supplements: int | None = Field(default=None, ge=0, le=2)
    cloud_consent: bool = False
    fixed_plan: list[SubtaskSpec] | None = Field(default=None, min_length=1, max_length=6)
    strategy: Literal["legacy", "generic_fixed", "controlled"] | None = None
    use_erp: bool = False
    erp_with_documents: bool = False
    skill: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    analysis_file: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    analysis_plan: TableAnalysis | None = None
    analysis_model_plan: bool = False
    analytics_file: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    analytics_erp: bool = False
    analytics_model_plan: bool = False
    feishu_snapshots: list[Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]] = Field(default_factory=list, max_length=4)
    feishu_agent: bool = False
    feishu_cloud_consent: bool = False
    memory: bool = False
    memory_cloud_consent: bool = False


class CreateTask(BaseModel):
    provider: Literal["deepseek", "openai", "ollama", "mock"] | None = None
    model_ref: str | None = Field(default=None, max_length=200)
    question: str = Field(min_length=8, max_length=2000)
    scope: str = Field(default="", max_length=500)
    mode: Literal["single", "multi"] = "single"
    options: ResearchOptions | None = None

    @model_validator(mode="after")
    def fixed_plan_requires_multi(self):
        options = self.options
        if options and (options.analytics_file or options.analytics_erp or options.analytics_model_plan):
            if (self.mode != "multi" or bool(options.analytics_file) == options.analytics_erp
                    or options.analytics_erp and options.analytics_model_plan
                    or any((options.use_erp, options.erp_with_documents, options.analysis_file,
                            options.analysis_plan, options.analysis_model_plan, options.fixed_plan,
                            options.document_ids, options.feishu_snapshots, options.feishu_agent,
                            options.skill, options.strategy, options.memory))):
                raise ValueError("Analytics requires one source and multi mode with dedicated analysis options")
        if self.options and self.options.use_erp and (self.mode != "multi" or self.options.fixed_plan):
            raise ValueError("ERP tools require multi mode without a supplied plan")
        if self.mode == "single" and self.options and self.options.fixed_plan is not None:
            raise ValueError("Fixed plans require multi mode")
        if self.options and self.options.strategy in {"generic_fixed", "controlled"} and (
            self.mode != "multi" or self.options.fixed_plan is not None
        ):
            raise ValueError("Public planning strategies require multi mode without a supplied plan")
        return self


class FileUpload(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    content_base64: str = Field(min_length=1, max_length=8_388_608)


class IngestText(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=20, max_length=200_000)
    source_ref: str = Field(default="local-document", max_length=200)


class Evidence(BaseModel):
    source_id: str
    title: str
    locator: str
    excerpt: str
    source_type: Literal["local", "external"]
    retrieved_at: str
    query: str
    document_id: str | None = None
    chunk_id: str | None = None
    source_ref: str | None = None
    score: float | None = None
    provenance: dict | None = None

    @model_serializer(mode="wrap")
    def serialize_evidence(self, handler):
        data = handler(self)
        if self.provenance is None:
            data.pop("provenance", None)
        return data


class SubtaskView(BaseModel):
    task_id: str
    subtask_id: str
    objective: str
    scope: str
    dimensions: list[str]
    constraints: list[str]
    initial_queries: list[str]
    queries: list[str]
    status: Literal["pending", "running", "completed", "insufficient", "failed", "timed_out"]
    generation: int
    attempts: int
    total_attempts: int = 0
    failures: list[dict] = Field(default_factory=list)
    retrieval_rounds: int
    rounds: list[dict]
    sources: list[Evidence]
    model_calls: int
    started_at: str | None = None
    completed_at: str | None = None
    error_code: str | None = None
    conclusion: str | None = None
    covered_dimensions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    supplement: dict | None = None
    facts: list[dict] = Field(default_factory=list)


class MultiProgress(BaseModel):
    phase: str
    subtask_count: int
    completed_subtask_count: int
    settled_subtask_count: int
    evidence_count: int
    report_source_count: int
    model_calls: int
    supplemented_subtask_count: int
    report_status: Literal["pending", "completed", "failed"]
    quality: Literal["full", "partial", "insufficient", "invalid"] | None = None
    subtasks: list[SubtaskView]


class TaskView(BaseModel):
    id: str
    question: str
    scope: str
    status: Literal["pending", "running", "completed", "failed", "interrupted", "timed_out", "cancelled"]
    phase: str
    created_at: str
    updated_at: str
    error_code: str | None = None
    report: str | None = None
    sources: list[Evidence] = Field(default_factory=list)
    trace: list[str] = Field(default_factory=list)
    tool_errors: list[str] = Field(default_factory=list)
    evidence_status: Literal["unassessed", "no_evidence", "unverified"] = "unassessed"
    research: dict = Field(default_factory=dict)
    model_calls: int = 0
    external_calls: list[dict] = Field(default_factory=list)
    model_events: list[dict] = Field(default_factory=list)
    options: dict | None = None
    usage: dict = Field(default_factory=dict)
    budget: dict = Field(default_factory=dict)
    mode: Literal["single", "multi"] = "single"
    progress: MultiProgress | None = None


class ResearchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: str = Field(min_length=1, max_length=300)
    questions: list[str] = Field(min_length=1, max_length=3)
    queries: list[str] = Field(min_length=1, max_length=2)


class EvidenceAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sufficient: bool
    reason: str = Field(min_length=1, max_length=600)
    source_ids: list[str] = Field(max_length=10)
    missing_information: list[str] = Field(max_length=4)
    next_queries: list[str] = Field(max_length=2)


class GroundedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=600)
    source_id: str
    quote: str = Field(min_length=1, max_length=400)


class StructuredReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    answer_status: Literal["answered", "insufficient_evidence"]
    claims: list[GroundedClaim] = Field(max_length=8)
    limitations: list[str] = Field(min_length=1, max_length=5)
