"""User settings stored in ~/.config/deepl-linux/config.json."""

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import languages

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
    smart_target: bool = True      # text already in the target language goes to the second one
    second_lang: str = ""          # "" = Turkish for an English target, English otherwise
    context: str = ""              # steers the translation; DeepL neither translates nor bills it
    selection_icon: bool = True    # offer an icon next to text selected elsewhere

    @property
    def effective_api_key(self) -> str:
        return os.environ.get("DEEPL_AUTH_KEY") or self.api_key

    def second_for(self, target: str) -> str:
        """The second language to use with this target."""
        return self.second_lang or ("TR" if base_lang(target) == "EN" else "EN-US")

    def set_target(self, target: str) -> None:
        """Change the target; picking the second language makes the old target the second one."""
        old = self.target_lang
        if base_lang(target) != base_lang(old) and base_lang(target) == base_lang(self.second_for(old)):
            self.second_lang = old
        self.target_lang = target

    @classmethod
    def load(cls) -> "Config":
        try:
            data = CONFIG_FILE.read_bytes()
        except OSError:
            return cls()
        return cls._parse(data)[0]

    @classmethod
    def _parse(cls, data: bytes) -> tuple["Config", bool]:
        """Return the settings and whether all of the file could be used."""
        config = cls()
        try:
            raw = json.loads(data.decode())
        except (ValueError, RecursionError):
            return config, False
        if not isinstance(raw, dict):
            return config, False
        valid = {
            "api_key": lambda v: isinstance(v, str),
            "source_lang": lambda v: isinstance(v, str) and v in languages.SOURCE,
            "target_lang": lambda v: isinstance(v, str) and v in languages.TARGET,
            "formality": lambda v: isinstance(v, str),
            "ocr_languages": lambda v: isinstance(v, list) and all(isinstance(c, str) for c in v),
            "history_enabled": lambda v: isinstance(v, bool),
            "close_on_copy": lambda v: isinstance(v, bool),
            "smart_target": lambda v: isinstance(v, bool),
            "second_lang": lambda v: isinstance(v, str) and (v == "" or v in languages.TARGET),
            "context": _is_text,
            "selection_icon": lambda v: isinstance(v, bool),
        }
        clean = True
        for name, is_valid in valid.items():
            if name not in raw:
                continue
            if is_valid(raw[name]):
                setattr(config, name, raw[name])
            else:
                clean = False
        return config, clean

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        # Don't lose a damaged or hand-edited file: keep a copy before overwriting it.
        try:
            old = CONFIG_FILE.read_bytes()
        except FileNotFoundError:
            old = None
        if old is not None and not self._parse(old)[1]:
            _write_private(CONFIG_FILE.with_name(CONFIG_FILE.name + ".bak"), old)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        # ASCII escapes: a lone surrogate in a pasted key could not be encoded as UTF-8.
        _write_private(tmp, json.dumps(asdict(self), indent=2).encode())
        os.replace(tmp, CONFIG_FILE)


def _is_text(value) -> bool:
    """A string that can be sent: a lone surrogate cannot be encoded."""
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def base_lang(code: str) -> str:
    """The language without its variant: EN-GB -> EN."""
    return code.split("-")[0].upper()


def _write_private(path: Path, data: bytes) -> None:
    # The file holds the API key, so keep it private, even if it already existed.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(fd, 0o600)
        f.write(data)
