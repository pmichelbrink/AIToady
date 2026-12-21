"""Runtime settings: defaults, overridden by config.json, overridden by environment variables."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = Path(os.getenv("EMAIL_ARCHIVE_CONFIG", str(APP_ROOT / "config.json")))

DEFAULT_PROVIDERS = [
    {"name": "Ollama", "type": "ollama", "url": "http://127.0.0.1:11434"},
    {"name": "LM Studio", "type": "openai", "url": "http://127.0.0.1:1234/v1"},
    {"name": "llama.cpp", "type": "openai", "url": "http://127.0.0.1:8080/v1"},
    {"name": "Jan", "type": "openai", "url": "http://127.0.0.1:1337/v1"},
]


@dataclass(frozen=True)
class Provider:
    name: str
    type: str  # "ollama" or "openai" (any OpenAI-compatible server)
    url: str


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = "0.0.0.0"
    port: int = 8020
    providers: tuple[Provider, ...] = field(default_factory=tuple)
    default_chat_model: str = "Ollama::gemma4:12b"
    default_embedding_model: str = "Ollama::qwen3-embedding:0.6b"
    num_ctx: int = 16384
    max_context_messages: int = 12
    request_timeout: float = 600.0
    save_raw_eml: bool = False
    require_access_code: bool = True
    frontend_dist: Path = APP_ROOT / "frontend" / "dist"


def _load_file() -> dict:
    if CONFIG_FILE.is_file():
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    return {}


def load_settings() -> Settings:
    cfg = _load_file()
    env = os.environ

    def pick(key: str, env_name: str, default, cast=str):
        if env_name in env:
            value = env[env_name]
            if cast is bool:
                return value.strip().lower() in ("1", "true", "yes", "on")
            return cast(value)
        return cfg.get(key, default)

    providers = tuple(Provider(p["name"], p["type"], p["url"].rstrip("/"))
                      for p in cfg.get("providers", DEFAULT_PROVIDERS))
    return Settings(
        data_dir=Path(pick("dataDir", "EMAIL_DATA_DIR", r"C:\AIToady\EmailArchive")),
        host=pick("host", "EMAIL_HOST", "0.0.0.0"),
        port=int(pick("port", "EMAIL_PORT", 8020, int)),
        providers=providers,
        default_chat_model=pick("defaultChatModel", "EMAIL_CHAT_MODEL", "Ollama::gemma4:12b"),
        default_embedding_model=pick("defaultEmbeddingModel", "EMAIL_EMBED_MODEL",
                                     "Ollama::qwen3-embedding:0.6b"),
        num_ctx=int(pick("numCtx", "EMAIL_NUM_CTX", 16384, int)),
        max_context_messages=int(pick("maxContextMessages", "EMAIL_MAX_CONTEXT_MESSAGES", 12, int)),
        request_timeout=float(pick("requestTimeout", "EMAIL_REQUEST_TIMEOUT", 600.0, float)),
        save_raw_eml=bool(pick("saveRawEml", "EMAIL_SAVE_RAW_EML", False, bool)),
        require_access_code=bool(pick("requireAccessCode", "EMAIL_REQUIRE_ACCESS_CODE", True, bool)),
    )


settings = load_settings()
