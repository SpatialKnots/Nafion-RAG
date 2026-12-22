from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"
    database_url: str = "postgresql+psycopg://ariadne:ariadne@localhost:5432/ariadne?connect_timeout=5"
    data_root: Path = Path("data")
    default_collection: str = "literature"
    grobid_url: str = "http://localhost:8070"
    ocr_languages: str = "eng+rus"
    ocr_enabled: bool = True
    ocr_command: str = "ocrmypdf"
    ocr_timeout_seconds: int = Field(default=900, ge=1)
    chunk_target_chars: int = Field(default=4500, ge=1000)
    chunk_overlap_chars: int = Field(default=600, ge=0)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    multilingual_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    cross_lingual_multilingual_embeddings_enabled: bool = False
    hybrid_rrf_k: int = Field(default=60, ge=1)
    hybrid_candidate_multiplier: int = Field(default=5, ge=1)
    hybrid_max_candidate_k: int = Field(default=500, ge=1)
    default_top_k: int = 10
    search_max_top_k: int = Field(default=100, ge=1)
    result_page_size_max: int = Field(default=100, ge=1)
    rag_provider: str = "gigachat"
    rag_retrieval_method: str = "hybrid_cross_lingual"
    rag_top_k: int = Field(default=5, ge=1)
    rag_max_claims: int = Field(default=5, ge=1)
    rag_methods_identity_policy: Literal["disabled", "ordered_methods_identity_v0.2"] = "disabled"
    rag_table_explanation_retention: bool = False
    rag_drying_duration_observation: bool = True
    rag_optimized_prepare_snapshot: Path | None = None
    gigachat_credentials: str = Field(default="", repr=False)
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_ca_bundle_file: str = ""
    rag_gigachat_max_tokens: int = Field(default=1200, ge=1)
    rag_answer_top_p: float | None = Field(default=0.5, ge=0, le=1)
    rag_model: str = "GigaChat-2-Max"
    rag_timeout_seconds: int = Field(default=120, ge=1)
    enable_external_metadata_lookup: bool = False
    upload_max_file_size_mb: int = Field(default=100, ge=1)
    upload_max_files_per_request: int = Field(default=10, ge=1)
    upload_read_chunk_bytes: int = Field(default=1024 * 1024, ge=1024)
    ingestion_poll_seconds: int = Field(default=2, ge=1)
    ingestion_lease_seconds: int = Field(default=1200, ge=1)
    ingestion_heartbeat_seconds: int = Field(default=30, ge=1)
    ingestion_max_attempts: int = Field(default=3, ge=1)
    ingestion_failed_retention_days: int = Field(default=7, ge=1)
    ingestion_worker_id: str = ""
    worker_role: str = "all"
    library_scan_enabled: bool = True
    library_scan_interval_seconds: int = Field(default=60, ge=1)
    library_scan_batch_size: int = Field(default=500, ge=1)
    vector_auto_rebuild_enabled: bool = True
    vector_rebuild_debounce_seconds: int = Field(default=10, ge=0)
    vector_rebuild_poll_seconds: int = Field(default=2, ge=1)
    vector_rebuild_lease_seconds: int = Field(default=1800, ge=1)
    vector_rebuild_heartbeat_seconds: int = Field(default=30, ge=1)
    vector_rebuild_max_attempts: int = Field(default=3, ge=1)
    vector_rebuild_batch_size: int = Field(default=64, ge=1)
    vector_index_keep_generations: int = Field(default=2, ge=1)
    vector_index_cache_enabled: bool = True
    vector_index_cache_max_items: int = Field(default=2, ge=1)
    vector_index_use_mmap: bool = False
    vector_staging_retention_hours: int = Field(default=24, ge=1)
    context_max_neighbor_chunks: int = Field(default=3, ge=0, le=10)
    context_max_chars: int = Field(default=30000, ge=1)
    context_max_pages: int = Field(default=5, ge=1, le=20)
    context_highlight_max_terms: int = Field(default=12, ge=1, le=50)
    text_quality_short_page_chars: int = Field(default=200, ge=1)
    text_quality_control_char_ratio: float = Field(default=0.02, ge=0.0, le=1.0)
    ocr_reprocess_allow_existing: bool = False

    @field_validator("rag_answer_top_p", mode="before")
    @classmethod
    def blank_uses_provider_default(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def validate_ingestion_timing(self) -> Settings:
        if self.ingestion_heartbeat_seconds >= self.ingestion_lease_seconds:
            raise ValueError("INGESTION_HEARTBEAT_SECONDS must be less than INGESTION_LEASE_SECONDS")
        if self.vector_rebuild_heartbeat_seconds >= self.vector_rebuild_lease_seconds:
            raise ValueError("VECTOR_REBUILD_HEARTBEAT_SECONDS must be less than VECTOR_REBUILD_LEASE_SECONDS")
        if self.worker_role not in {"ingestion", "vector", "library", "all"}:
            raise ValueError("WORKER_ROLE must be one of: ingestion, vector, library, all")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
