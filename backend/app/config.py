"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv_file(env_path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing non-empty OS env vars."""
    if not env_path.is_file():
        return

    try:
        from dotenv import load_dotenv  # type: ignore[import-not-found]

        load_dotenv(dotenv_path=env_path, override=False)
        return
    except Exception:
        pass

    try:
        raw_text = env_path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        if not os.environ.get(key):
            os.environ[key] = val


_load_dotenv_file(PROJECT_ROOT / ".env")
if (Path.cwd() / ".env").resolve() != (PROJECT_ROOT / ".env").resolve():
    _load_dotenv_file(Path.cwd() / ".env")


_PLACEHOLDER_MARKERS = (
    "pega_aqui",
    "your_api_key",
    "tu_clave",
    "change_me",
    "replace_me",
    "paste_your",
)


def _is_usable_key(val: str) -> bool:
    cleaned = (val or "").strip()
    if not cleaned:
        return False
    low = cleaned.lower()
    return not any(marker in low for marker in _PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    """Typed configuration for SciTrace backend."""

    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    llm_api_key: str = Field(default="", description="API key for OpenAI-compatible LLM provider")
    llm_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai/",
        description="Base URL for OpenAI-compatible chat completions endpoint",
    )
    llm_model: str = Field(default="gemini-3.5-flash-lite", description="Default fast LLM model")
    llm_strong_model: str = Field(
        default="gemini-3.5-flash-lite",
        description="LLM model for extraction, verification, and red-teaming (kept fast & low-cost by default)",
    )
    llm_fallback_model: str = Field(
        default="gemini-3.1-flash-lite",
        description="Fallback LLM model used when primary/strong model fails after retries",
    )
    llm_timeout_seconds: float = Field(
        default=90.0,
        gt=0,
        description="HTTP request timeout in seconds for LLM completions",
    )

    openalex_mailto: str = Field(
        default="research@example.com",
        description="Contact email for OpenAlex polite pool",
    )

    max_hops: int = Field(default=2, ge=1, le=5, description="Maximum recursive citation hops")
    max_claims: int = Field(default=10, ge=1, le=50, description="Maximum claims extracted per paper")

    data_dir: Path = Field(
        default=Path("./data"),
        description="Base directory for SQLite database and disk cache",
    )

    def model_post_init(self, __context: object) -> None:
        """Resolve API key / provider / model env fallbacks safely and ensure local directories exist."""
        resolved_source = ""
        if _is_usable_key(self.llm_api_key):
            self.llm_api_key = self.llm_api_key.strip()
            resolved_source = "LLM_API_KEY"
        else:
            self.llm_api_key = ""
            for env_name in ("LLM_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
                candidate = (os.getenv(env_name) or "").strip()
                if _is_usable_key(candidate):
                    self.llm_api_key = candidate
                    resolved_source = env_name
                    break

        explicit_base_url = bool((os.getenv("LLM_BASE_URL") or "").strip())
        explicit_model = bool((os.getenv("LLM_MODEL") or os.getenv("GEMINI_MODEL") or "").strip())
        explicit_strong = bool((os.getenv("LLM_STRONG_MODEL") or os.getenv("GEMINI_STRONG_MODEL") or "").strip())
        explicit_fallback = bool((os.getenv("LLM_FALLBACK_MODEL") or os.getenv("GEMINI_FALLBACK_MODEL") or "").strip())

        is_gemini_base_url = "generativelanguage.googleapis.com" in (self.llm_base_url or "").lower()
        is_openai_sk_in_llm_key = (
            resolved_source == "LLM_API_KEY"
            and self.llm_api_key.startswith("sk-")
            and not self.llm_api_key.startswith("sk-or-")
            and not explicit_base_url
            and is_gemini_base_url
        )
        if (
            resolved_source == "OPENAI_API_KEY" and (not explicit_base_url or is_gemini_base_url)
        ) or is_openai_sk_in_llm_key:
            self.llm_base_url = "https://api.openai.com/v1"
            if not explicit_model or (self.llm_model or "").strip().lower().startswith("gemini"):
                self.llm_model = "gpt-4o-mini"
            if not explicit_strong or (self.llm_strong_model or "").strip().lower().startswith("gemini"):
                self.llm_strong_model = "gpt-4.1-mini"
            if not explicit_fallback or (self.llm_fallback_model or "").strip().lower().startswith("gemini"):
                self.llm_fallback_model = "gpt-4o-mini"

        if not (self.llm_base_url or "").strip():
            self.llm_base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
        else:
            self.llm_base_url = self.llm_base_url.strip()

        if not (self.llm_model or "").strip():
            self.llm_model = (os.getenv("GEMINI_MODEL") or "").strip() or "gemini-3.5-flash-lite"
        else:
            self.llm_model = self.llm_model.strip()

        if not (self.llm_strong_model or "").strip():
            self.llm_strong_model = (
                (os.getenv("GEMINI_STRONG_MODEL") or "").strip() or "gemini-3.5-flash-lite"
            )
        else:
            self.llm_strong_model = self.llm_strong_model.strip()

        if not (self.llm_fallback_model or "").strip():
            self.llm_fallback_model = (
                (os.getenv("GEMINI_FALLBACK_MODEL") or "").strip() or "gemini-3.1-flash-lite"
            )
        else:
            self.llm_fallback_model = self.llm_fallback_model.strip()

    @property
    def resolved_data_dir(self) -> Path:
        """Resolve relative data paths against the project root for consistency."""
        if self.data_dir.is_absolute():
            return self.data_dir
        return (PROJECT_ROOT / self.data_dir).resolve()

    @property
    def sqlite_path(self) -> Path:
        """Path to the local SQLite database file."""
        return self.resolved_data_dir / "scitrace.db"

    @property
    def pdf_cache_dir(self) -> Path:
        """Directory for cached PDF files."""
        return self.resolved_data_dir / "cache" / "pdfs"

    @property
    def api_cache_dir(self) -> Path:
        """Directory for cached JSON responses from external academic APIs."""
        return self.resolved_data_dir / "cache" / "api"

    def ensure_directories(self) -> None:
        """Create data and cache directories if they do not exist."""
        for directory in (self.resolved_data_dir, self.pdf_cache_dir, self.api_cache_dir):
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton settings instance."""
    return Settings()


settings = get_settings()
