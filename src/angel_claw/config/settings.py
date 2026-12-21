from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import List, Optional


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Gateway Settings
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False
    webhook_key: Optional[str] = Field(None, validation_alias="WEBHOOK_KEY")

    # LLM Settings
    model: str = Field("openai/gpt-4o-mini", validation_alias="MODEL")
    api_key: Optional[str] = Field(None, validation_alias="MODEL_KEY")
    api_base: Optional[str] = Field(None, validation_alias="MODEL_BASE_URL")

    # Auth Settings
    auth_mode: str = Field("shopyo", validation_alias="ANGEL_CLAW_AUTH_MODE")
    # Open signup is opt-in: a self-registered account gets a full agent with
    # tool and skill-upload access, so it must be a deliberate choice.
    allow_registration: bool = Field(False, validation_alias="ALLOW_REGISTRATION")

    # Data & Persistence Settings
    user_data_root: str = Field("~/.angelclaw", validation_alias="USER_DATA_ROOT")

    @property
    def data_dir(self) -> Path:
        p = Path(self.user_data_root).expanduser()
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Holds API keys, chat history and secrets: owner-only.
        try:
            p.chmod(0o700)
        except OSError:
            pass
        return p

    @property
    def db_path(self) -> str:
        return str(self.data_dir / "angelclaw.db")

    @property
    def memory_persist_dir(self) -> str:
        p = self.data_dir / "vaults"
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    @property
    def telegram_persist_dir(self) -> str:
        p = self.data_dir / "bridges" / "telegram"
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    @property
    def whatsapp_persist_dir(self) -> str:
        p = self.data_dir / "bridges" / "whatsapp"
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    # Proactive Messaging Settings
    proactive_webhook_url: Optional[str] = Field(
        None, validation_alias="PROACTIVE_WEBHOOK_URL"
    )

    # Telegram Bridge Settings
    telegram_token: Optional[str] = Field(None, validation_alias="TELEGRAM_TOKEN")

    # WhatsApp Bridge Settings
    whatsapp_enabled: bool = Field(False, validation_alias="WHATSAPP_ENABLED")

    # Search Settings
    brave_api_key: Optional[str] = Field(None, validation_alias="BRAVE_API_KEY")
    exa_api_key: Optional[str] = Field(None, validation_alias="EXA_API_KEY")

    # MCP Settings
    # Example format: '{"server1": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything"]}, "server2": {"url": "http://localhost:3000/sse"}}'
    mcp_servers: Optional[str] = Field(None, validation_alias="MCP_SERVERS")
    # Example format: '{"server2": {"token": "my-secret-token"}}'
    mcp_auth: Optional[str] = Field(None, validation_alias="MCP_AUTH")
    mcp_timeout: int = Field(30, validation_alias="MCP_TIMEOUT")
    mcp_max_concurrency: int = Field(10, validation_alias="MCP_MAX_CONCURRENCY")
    mcp_max_output_size: int = Field(15000, validation_alias="MCP_MAX_OUTPUT_SIZE")

    # Lane Queue Settings
    lane_queue_global_max_tasks: int = Field(
        100, validation_alias="LANE_QUEUE_GLOBAL_MAX_TASKS"
    )
    lane_queue_default_concurrency: int = Field(
        2, validation_alias="LANE_QUEUE_DEFAULT_CONCURRENCY"
    )
    lane_queue_num_workers: int = Field(4, validation_alias="LANE_QUEUE_NUM_WORKERS")
    lane_queue_task_timeout_seconds: int = Field(
        300, validation_alias="LANE_QUEUE_TASK_TIMEOUT_SECONDS"
    )
    lane_queue_max_lane_depth: int = Field(
        100, validation_alias="LANE_QUEUE_MAX_LANE_DEPTH"
    )

    # Email Settings (IMAP/SMTP)
    smtp_host: Optional[str] = Field(None, validation_alias="SMTP_HOST")
    smtp_port: int = Field(587, validation_alias="SMTP_PORT")
    smtp_user: Optional[str] = Field(None, validation_alias="SMTP_USER")
    smtp_password: Optional[str] = Field(None, validation_alias="SMTP_PASSWORD")
    smtp_use_tls: bool = Field(True, validation_alias="SMTP_USE_TLS")

    # Google Calendar Settings (Service Account JSON)
    google_client_id: Optional[str] = Field(None, validation_alias="GOOGLE_CLIENT_ID")

    # Sandboxing (SaaS Grade)
    docker_sandboxing_enabled: bool = Field(
        False, validation_alias="DOCKER_SANDBOXING_ENABLED"
    )
    docker_runtime: str = Field(
        "runc", validation_alias="DOCKER_RUNTIME"
    )  # Use "runsc" for gVisor
    docker_image: str = Field("python:3.11-slim", validation_alias="DOCKER_IMAGE")
    docker_timeout: int = Field(30, validation_alias="DOCKER_TIMEOUT")

    # Redis Settings (Scalability)
    redis_enabled: bool = Field(False, validation_alias="REDIS_ENABLED")
    redis_url: str = Field("redis://localhost:6379/0", validation_alias="REDIS_URL")
    redis_queue_name: str = Field(
        "angel_claw_lane_queue", validation_alias="REDIS_QUEUE_NAME"
    )

    # Database Settings (Scalability)
    # Optional: Use a single high-performance database (Postgres/MySQL) via SQLAlchemy URI
    # If not provided, defaults to isolated per-user SQLite files.
    history_database_uri: Optional[str] = Field(
        None, validation_alias="HISTORY_DATABASE_URI"
    )

    # Caching Settings (Performance)
    cache_enabled: bool = Field(False, validation_alias="CACHE_ENABLED")
    cache_ttl: int = Field(3600, validation_alias="CACHE_TTL")  # 1 hour default

    # Credit System Settings
    initial_free_credits: int = Field(1000, validation_alias="INITIAL_FREE_CREDITS")
    credits_enabled: bool = Field(True, validation_alias="CREDITS_ENABLED")

    # Agent project settings (populated by angel_claw.project / Agent)
    agent_root: Optional[str] = None
    agent_name: Optional[str] = None
    agent_skills_dirs: List[str] = Field(default_factory=list)
    web_host: str = "127.0.0.1"
    web_port: int = 5000
    web_enabled: bool = True
    # Optional tool policy (see improv-plan.md §9.3)
    policy_require_approval: List[str] = Field(default_factory=list)
    policy_deny: List[str] = Field(default_factory=list)


from contextvars import ContextVar

base_settings = Settings()
_current_settings: ContextVar[Optional[Settings]] = ContextVar(
    "angel_claw_current_settings", default=None
)


class SettingsProxy:
    """Attribute access resolves to the active agent's Settings (contextvar) or default.

    Existing modules do ``from angel_claw.config import settings`` and read
    attributes at call time; proxying keeps that API while letting ``Agent`` run
    with its own isolated settings instance.
    """

    def _resolve(self) -> Settings:
        return _current_settings.get() or base_settings

    def __getattr__(self, name):
        return getattr(self._resolve(), name)

    def __setattr__(self, name, value):
        setattr(self._resolve(), name, value)

    def __repr__(self):
        return repr(self._resolve())

    @property
    def active(self) -> Settings:
        return self._resolve()


settings = SettingsProxy()

