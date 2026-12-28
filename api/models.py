from pydantic import BaseModel, Field


class ClassificationResult(BaseModel):
    estrato: str
    justification: str
    selected_metric: str | None = None
    winning_percentile: float | None = None
    interval_label: str | None = None
    all_candidates: list[dict] = Field(default_factory=list)


class ClassifyResponse(BaseModel):
    issn: str
    eissn: str | None = None
    title: str
    area: str = "Nutrição"
    jif: float | None = None
    jif_percentile: float | None = None
    citescore: float | None = None
    citescore_percentile: float | None = None
    max_percentile: float | None = None
    # Campos espelhados para compatibilidade com módulos existentes do frontend
    jcr: float | None = None
    citeScore: float | None = None
    indexers: list[str] = Field(default_factory=list)
    classification: ClassificationResult
    data_status: str = "complete"
    warnings: list[dict] = Field(default_factory=list)
    jcr_source: str | None = None
    citescore_source: str | None = None


class BatchClassifyRequest(BaseModel):
    issns: list[str]


class BatchSearchRequest(BaseModel):
    queries: list[str]


class DbSummaryItem(BaseModel):
    issn: str
    title: str
    area: str = "Nutrição"


class SearchResult(BaseModel):
    issn: str
    title: str
    area: str = "Nutrição"
    source: str


class MatchCandidate(BaseModel):
    issn: str
    title: str
    score: float


class MatchResult(BaseModel):
    issn: str | None
    confidence: str  # "high" | "review" | "none"
    score: float
    stage: str  # "alias" | "exact" | "issn-extracted" | "containment" | "jaccard" | "crossref" | "none"
    candidates: list[MatchCandidate] = Field(default_factory=list)


class MatchBatchRequest(BaseModel):
    queries: list[str]
    article_titles: list[str] | None = None


class MatchBatchResponse(BaseModel):
    results: list[MatchResult]
    count: int


class MatchLattesRequest(BaseModel):
    text: str
    researcher_name: str | None = None


class OrcidAnalyzeRequest(BaseModel):
    orcid: str
    year_from: int | None = None
    year_to: int | None = None
    include_unclassified: bool = True


class SaveAliasRequest(BaseModel):
    journal_name: str
    issn: str


class FeedbackRequest(BaseModel):
    query: str
    wrong_issn: str | None = None
    right_issn: str | None = None
