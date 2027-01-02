from decimal import Decimal
from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        def infrastructure(source):
            def read():
                return {key: value for key, value in source().items()
                        if not cls.is_model_field(key)}
            return read
        return (init_settings, infrastructure(env_settings),
                infrastructure(dotenv_settings), infrastructure(file_secret_settings))

    @staticmethod
    def is_model_field(name):
        name = name.lower()
        return (name in {"ai_mode", "chat_provider", "model_endpoints", "retrieval_mode"}
                or name.startswith(("deepseek_", "embedding_", "reranker_", "knowledge_min_"))
                or name == "knowledge_top_k")

    app_env: str = "development"
    eval_embedded: bool = True
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    demo_login_enabled: bool = True
    recruiter_demo_enabled: bool = False
    session_hours: int = Field(default=8, ge=1, le=168)
    app_name: str = "TexAgent API"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"
    ai_mode: str = Field(default="mock", pattern="^(mock|live)$")
    model_encryption_key: SecretStr = SecretStr("")
    chat_provider: str = "deepseek"
    embedding_endpoint: str = ""
    embedding_request_model: str = ""
    embedding_key: SecretStr = SecretStr("")
    embedding_price: Decimal | None = None
    embedding_limit: Decimal | None = None
    embedding_rolling: Decimal | None = None
    deepseek_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = Field(default="deepseek-flash", min_length=1, max_length=100)
    deepseek_enable_understanding: bool = False
    deepseek_timeout_seconds: float = Field(default=20.0, gt=0, le=120, allow_inf_nan=False)
    # Per inbound message ceiling. Live model calls stay disabled until explicitly budgeted.
    deepseek_message_budget_cny: Decimal | None = Field(default=None, gt=0)
    # Rolling application-wide ceiling across all batches and users.
    deepseek_rolling_budget_cny: Decimal | None = Field(default=None, gt=0)
    deepseek_temperature: float = Field(default=0.1, ge=0, le=2, allow_inf_nan=False)
    deepseek_max_tokens: int = Field(default=800, ge=64, le=4096)
    deepseek_input_cny_per_million: Decimal | None = Field(default=None, ge=0)
    deepseek_cached_input_cny_per_million: Decimal | None = Field(default=None, ge=0)
    deepseek_output_cny_per_million: Decimal | None = Field(default=None, ge=0)

    @field_validator("deepseek_base_url")
    @classmethod
    def validate_deepseek_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("DeepSeek base URL must be HTTPS without credentials, query or fragment")
        return value.rstrip("/")

    @field_validator(
        "deepseek_input_cny_per_million", "deepseek_cached_input_cny_per_million",
        "deepseek_output_cny_per_million", "deepseek_message_budget_cny", "deepseek_rolling_budget_cny", mode="before",
    )
    @classmethod
    def empty_price_is_unconfigured(cls, value: object) -> object:
        return None if value == "" else value
    celery_broker_url: str = "redis://127.0.0.1:6379/0"
    celery_result_backend: str = "redis://127.0.0.1:6379/1"
    knowledge_task_concurrency: int = Field(default=4, ge=1, le=32)
    database_url: str = "postgresql+psycopg://agent:agent_dev_only@localhost:5432/textile_agent"
    demo_template_path: str = "samples/demo.json"
    embedding_mode: str = Field(default="mock", pattern="^(mock|local)$")
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_model_path: str | None = None
    knowledge_top_k: int = Field(default=5, ge=1, le=10)
    knowledge_min_cosine: float = Field(default=0.6, ge=-1, le=1, allow_inf_nan=False)
    knowledge_min_lexical_score: float = Field(default=0.1, ge=0, le=1, allow_inf_nan=False)
    reranker_mode: str = Field(default="off", pattern="^(off|local)$")
    reranker_model_path: str | None = None
    retrieval_mode: str = Field(default="auto", pattern="^(auto|keyword|vector|hybrid)$")
    reranker_top_n: int = Field(default=20, ge=10, le=40)
    reranker_threads: int = Field(default=3, ge=1, le=32)
    reranker_timeout_ms: int = Field(default=3000, gt=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
