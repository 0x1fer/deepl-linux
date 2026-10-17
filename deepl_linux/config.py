"""User settings stored in ~/.config/deepl-linux/config.json."""

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_ID = "io.github.deepl_linux"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "deepl-linux"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "deepl-linux"
CONFIG_FILE = CONFIG_DIR / "config.json"


@dataclass
class Config:
    api_key: str = ""
    source_lang: str = ""          # "" = auto-detect
    target_lang: str = "TR"
    formality: str = "default"
    ocr_languages: list[str] = field(default_factory=lambda: ["eng"])
    history_enabled: bool = True
    close_on_copy: bool = True

    @property
    def effective_api_key(self) -> str:
        return os.environ.get("DEEPL_AUTH_KEY") or self.api_key

    @classmethod
    def load(cls) -> "Config":
        try:
            raw = json.loads(CONFIG_FILE.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return cls()
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        # The file holds the API key, so keep it private.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)
        os.replace(tmp, CONFIG_FILE)
