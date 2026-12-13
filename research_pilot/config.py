"""Environment-only, fail-closed configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("./data")
    model_backend: str = "mock"
    search_backend: str = "none"
    max_rounds: int = 2
    min_evidence: int = 2
    max_sources: int = 10
    model_name: str = ""
    model_base_url: str = ""
    model_api_key: str = field(default="", repr=False)
    tavily_api_key: str = field(default="", repr=False)
    retrieval_backend: str = "lexical"
    postgres_dsn: str = field(default="", repr=False)
    vector_collection: str = "default"
    embedding_cache_dir: Path = Path("./data/models")
    vector_min_score: float = 0.5
    step_timeout_seconds: float = 30.0
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_query_instruction: bool = False
    model_context_tokens: int = 4096
    model_output_tokens: int = 768
    max_model_calls: int = 5
    task_timeout_seconds: float = 300.0
    retrieval_top_k: int = 5
    multi_max_subtasks: int = 4
    multi_max_concurrency: int = 3
    workbench_mode: bool = False
    max_supplement_rounds: int = 1
    corpus_enabled: bool = False
    corpus_rerank: bool = False
    corpus_targeting: bool = False
    evidence_quality: bool = False
    task_max_token_units: int = 0
    task_max_estimated_usd: float = 0
    memory_enabled: bool = False
    memory_backend: str = "lexical"
    memory_top_k: int = 4
    memory_token_budget: int = 1024

    @classmethod
    def from_env(cls) -> Settings:
        config = cls(
            data_dir=Path(os.getenv("RESEARCH_DATA_DIR", "./data")),
            model_backend=os.getenv("RESEARCH_MODEL_BACKEND", "mock"),
            search_backend=os.getenv("RESEARCH_SEARCH_BACKEND", "none"),
            max_rounds=int(os.getenv("RESEARCH_MAX_ROUNDS", "2")),
            min_evidence=int(os.getenv("RESEARCH_MIN_EVIDENCE", "2")),
            max_sources=int(os.getenv("RESEARCH_MAX_SOURCES", "10")),
            model_name=os.getenv("RESEARCH_OPENAI_MODEL", ""),
            model_base_url=os.getenv("RESEARCH_OPENAI_BASE_URL", ""),
            model_api_key="" if os.getenv("RESEARCH_LOCAL_FIRST")=="1" else os.getenv("RESEARCH_OPENAI_API_KEY", ""),
            tavily_api_key=os.getenv("RESEARCH_TAVILY_API_KEY", ""),
            retrieval_backend=os.getenv("RESEARCH_RETRIEVAL_BACKEND", "lexical"),
            postgres_dsn=os.getenv("RESEARCH_POSTGRES_DSN", ""),
            vector_collection=os.getenv("RESEARCH_VECTOR_COLLECTION", "default"),
            embedding_cache_dir=Path(os.getenv("RESEARCH_EMBEDDING_CACHE_DIR", "./data/models")),
            vector_min_score=float(os.getenv("RESEARCH_VECTOR_MIN_SCORE", "0.5")),
            step_timeout_seconds=float(os.getenv("RESEARCH_STEP_TIMEOUT_SECONDS", "30")),
            embedding_model=os.getenv("RESEARCH_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5"),
            embedding_query_instruction=os.getenv("RESEARCH_EMBEDDING_QUERY_INSTRUCTION", "false").lower() == "true",
            model_context_tokens=int(os.getenv("RESEARCH_MODEL_CONTEXT_TOKENS", "4096")),
            model_output_tokens=int(os.getenv("RESEARCH_MODEL_OUTPUT_TOKENS", "768")),
            max_model_calls=int(os.getenv("RESEARCH_MAX_MODEL_CALLS", "5")),
            task_timeout_seconds=float(os.getenv("RESEARCH_TASK_TIMEOUT_SECONDS", "300")),
            retrieval_top_k=int(os.getenv("RESEARCH_RETRIEVAL_TOP_K", "5")),
            multi_max_subtasks=int(os.getenv("RESEARCH_MULTI_MAX_SUBTASKS", "4")),
            multi_max_concurrency=int(os.getenv("RESEARCH_MULTI_MAX_CONCURRENCY", "3")),
            workbench_mode=os.getenv("RESEARCH_WORKBENCH_MODE") == "1",
            max_supplement_rounds=int(os.getenv("RESEARCH_MAX_SUPPLEMENT_ROUNDS", "1")),
            corpus_enabled=os.getenv("RESEARCH_CORPUS_ENABLED") == "1",
            corpus_rerank=os.getenv("RESEARCH_CORPUS_RERANK") == "1",
            corpus_targeting=os.getenv("RESEARCH_CORPUS_TARGETING") == "1",
            evidence_quality=os.getenv("RESEARCH_EVIDENCE_QUALITY") == "1",
            task_max_token_units=int(os.getenv("RESEARCH_TASK_MAX_TOKEN_UNITS", "0")),
            task_max_estimated_usd=float(os.getenv("RESEARCH_TASK_MAX_ESTIMATED_USD", "0")),
            memory_enabled=os.getenv("RESEARCH_MEMORY_ENABLED") == "1",
            memory_backend=os.getenv("RESEARCH_MEMORY_BACKEND", "lexical"),
            memory_top_k=int(os.getenv("RESEARCH_MEMORY_TOP_K", "4")),
            memory_token_budget=int(os.getenv("RESEARCH_MEMORY_TOKEN_BUDGET", "1024")),
        )
        config.validate()
        return config

    def validate(self) -> None:
        if (self.memory_enabled and not self.workbench_mode) or self.memory_backend not in {"lexical", "bge"}:
            raise ValueError("MEMORY_CONFIGURATION_INVALID")
        if not 1 <= self.memory_top_k <= 8 or not 128 <= self.memory_token_budget <= 2048:
            raise ValueError("MEMORY_RETRIEVAL_LIMIT_INVALID")
        if self.model_backend not in {"mock", "openai", "ollama", "deepseek"}:
            raise ValueError("Unsupported model backend")
        if self.search_backend not in {"none", "tavily"}:
            raise ValueError("RESEARCH_SEARCH_BACKEND must be none or tavily")
        if self.retrieval_backend not in {"lexical", "pgvector", "hybrid"}:
            raise ValueError("RESEARCH_RETRIEVAL_BACKEND must be lexical, pgvector or hybrid")
        if self.retrieval_backend != "lexical" and not self.postgres_dsn:
            raise ValueError("PgVector requires RESEARCH_POSTGRES_DSN")
        if self.retrieval_backend == "hybrid" and not self.corpus_enabled:
            raise ValueError("Hybrid retrieval requires the public corpus")
        if self.evidence_quality and (not self.corpus_enabled or self.model_backend not in {"ollama", "deepseek", "openai"}):
            raise ValueError("Evidence quality profile needs the public corpus and a structured provider")
        if not 0 <= self.task_max_token_units <= 1_000_000:
            raise ValueError("Invalid task token budget")
        if not 0 <= self.task_max_estimated_usd <= 5 or (
                self.task_max_estimated_usd and self.model_backend != "deepseek"):
            raise ValueError("Invalid task estimated-USD budget")
        if self.embedding_model not in {"BAAI/bge-small-en-v1.5", "BAAI/bge-small-zh-v1.5"}:
            raise ValueError("Unsupported embedding model")
        if self.embedding_query_instruction and self.embedding_model != "BAAI/bge-small-zh-v1.5":
            raise ValueError("Chinese query instruction requires Chinese embedding")
        if not self.vector_collection or len(self.vector_collection) > 100:
            raise ValueError("Invalid vector collection")
        if not 0 <= self.vector_min_score <= 1:
            raise ValueError("vector_min_score must be in [0, 1]")
        if not 0 < self.step_timeout_seconds <= 300:
            raise ValueError("step_timeout_seconds must be in (0, 300]")
        if not 1 <= self.max_rounds <= 3 or not 1 <= self.min_evidence <= 10:
            raise ValueError("Invalid round/evidence limits")
        if not 1 <= self.max_sources <= 20:
            raise ValueError("max_sources must be in [1, 20]")
        if not 1 <= self.retrieval_top_k <= 5:
            raise ValueError("retrieval_top_k must be in [1, 5]")
        if not 0 <= self.max_supplement_rounds <= 2 or (not self.workbench_mode and self.max_supplement_rounds != 1):
            raise ValueError("Invalid supplement round limit")
        if not 1 <= self.multi_max_subtasks <= 6 or not 1 <= self.multi_max_concurrency <= 6:
            raise ValueError("Multi-Agent subtask and concurrency limits must be in [1, 6]")
        if self.model_backend == "openai" and not (self.model_name and self.model_api_key):
            raise ValueError("Real model mode requires a model name and API key")
        if self.model_backend == "ollama":
            endpoint = urlparse(self.model_base_url)
            if (endpoint.scheme != "http" or endpoint.hostname not in
                    {"127.0.0.1", "localhost", "host.docker.internal"} or
                    endpoint.username or endpoint.password or endpoint.query or
                    endpoint.path.rstrip("/") != "/v1" or not self.model_name):
                raise ValueError("Ollama requires an explicit local /v1 URL and model name")
            if "cloud" in self.model_name.lower():
                raise ValueError("Cloud models are forbidden in local mode")
        if self.model_backend == "deepseek":
            endpoint = urlparse(self.model_base_url)
            if (endpoint.scheme != "https" or endpoint.hostname != "api.deepseek.com" or
                    endpoint.port not in {None, 443} or endpoint.username or endpoint.password or
                    endpoint.query or endpoint.fragment or endpoint.path.rstrip("/") not in {"", "/v1"}):
                raise ValueError("DeepSeek requires the official HTTPS endpoint")
            if self.model_name != "deepseek-flash" or not self.model_api_key.strip():
                raise ValueError("DeepSeek requires deepseek-flash and an environment API key")
            if not self.workbench_mode and (
                self.max_model_calls > 5 or self.task_timeout_seconds > 300 or self.model_output_tokens > 768
            ):
                raise ValueError("DeepSeek preview exceeds the 5-call/300s/768-output budget")
        context_ceiling = 32768 if self.workbench_mode and self.model_backend in {"deepseek", "openai"} else 8192
        if not 2048 <= self.model_context_tokens <= context_ceiling:
            raise ValueError(f"Context must be in [2048, {context_ceiling}]")
        if not 128 <= self.model_output_tokens <= 1536:
            raise ValueError("Output tokens must be in [128, 1536]")
        if not 3 <= self.max_model_calls <= (16 if self.workbench_mode else 8) or not 1 <= self.task_timeout_seconds <= 600:
            raise ValueError("Invalid model call/time budget")
        if self.workbench_mode and self.search_backend != "none":
            raise ValueError("Workbench only searches local documents")
        if self.search_backend == "tavily" and not self.tavily_api_key:
            raise ValueError("Tavily mode requires a search API key")
