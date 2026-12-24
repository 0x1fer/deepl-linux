"""Minimal client for the official DeepL API (https://developers.deepl.com)."""

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

FREE_HOST = "https://api-free.deepl.com"
PRO_HOST = "https://api.deepl.com"
TIMEOUT = 20
RETRY_CODES = {429, 500, 503, 504, 529}
RETRY_DELAYS = (1, 2)  # seconds; one entry per retry
MAX_RETRY_WAIT = 30    # if the server asks for longer, report the error instead


class DeepLError(Exception):
    pass


@dataclass
class Translation:
    text: str
    detected_source_language: str


@dataclass
class Language:
    code: str  # upper case, e.g. "DE" or "ZH-HANS"
    name: str  # in English
    usable_as_source: bool
    usable_as_target: bool


def host_for_key(key: str) -> str:
    # Free-tier keys end with ":fx".
    return FREE_HOST if key.strip().endswith(":fx") else PRO_HOST


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the Authorization header on to wherever a redirect points."""

    def redirect_request(self, *_):
        return None  # the 3xx answer is then raised as HTTPError


_opener = urllib.request.build_opener(_NoRedirect)


class DeepLClient:
    def __init__(self, auth_key: str):
        self.auth_key = auth_key.strip()
        # DEEPL_API_HOST points the client at another server (e.g. a local mock for testing).
        self.host = os.environ.get("DEEPL_API_HOST") or host_for_key(self.auth_key)

    def _request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        """Return the decoded JSON answer. Every failure is raised as DeepLError."""
        # Checked here because http.client's own error message would contain the key.
        if not (self.auth_key.isascii() and self.auth_key.isprintable()):
            raise DeepLError("API anahtarı geçersiz karakter içeriyor.")
        try:
            url = self.host + path
            if query:
                url += "?" + urllib.parse.urlencode(query)
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", f"DeepL-Auth-Key {self.auth_key}")
            req.add_header("User-Agent", "deepl-linux/0.1")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            return self._send(req)
        except DeepLError:
            raise
        except urllib.error.URLError as e:
            raise DeepLError(f"Bağlantı hatası: {e.reason}") from e
        except TimeoutError as e:
            raise DeepLError("Bağlantı zaman aşımına uğradı.") from e
        except (OSError, http.client.HTTPException) as e:
            raise DeepLError(f"Bağlantı hatası: {e}") from e
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise DeepLError("DeepL'den geçersiz yanıt geldi.") from e
        except Exception as e:
            raise DeepLError(f"Beklenmeyen hata: {type(e).__name__}") from e

    def _send(self, req: urllib.request.Request):
        for backoff in (*RETRY_DELAYS, None):
            try:
                with _opener.open(req, timeout=TIMEOUT) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                delay = _retry_delay(e, backoff)
                message = _http_error_message(e, self.auth_key) if delay is None else ""
                e.close()
                if delay is None:
                    raise DeepLError(message) from e
                time.sleep(delay)

    def translate(self, text: str, target_lang: str, source_lang: str | None = None,
                  formality: str | None = None) -> Translation:
        try:  # json.dumps would pass a lone surrogate on to the server
            text.encode()
        except UnicodeEncodeError as e:
            raise DeepLError("Metin geçersiz karakter içeriyor.") from e
        body = {"text": [text], "target_lang": target_lang}
        if source_lang:
            body["source_lang"] = source_lang
        if formality and formality != "default":
            body["formality"] = formality
        result = self._request("POST", "/v2/translate", body)
        with _parsing():
            t = result["translations"][0]
            if not isinstance(t["text"], str):
                raise TypeError("text")
            t["text"].encode()  # a lone surrogate cannot be shown, copied or stored
            return Translation(t["text"], str(t.get("detected_source_language") or ""))

    def languages(self) -> list[Language]:
        """The languages of text translation, source and target ones in one list."""
        result = self._request("GET", "/v3/languages", query={"resource": "translate_text"})
        with _parsing():
            if not isinstance(result, list):
                raise TypeError("languages")
            found = []
            for item in result:
                code, name = item["lang"], item["name"]
                if not isinstance(name, str):
                    raise TypeError("name")
                found.append(Language(code.upper(), name, bool(item.get("usable_as_source")),
                                      bool(item.get("usable_as_target"))))
            return found

    def usage(self) -> tuple[int, int]:
        result = self._request("GET", "/v2/usage")
        with _parsing():
            return int(result.get("character_count", 0)), int(result.get("character_limit", 0))


@contextmanager
def _parsing():
    """Turn an answer of an unexpected shape into DeepLError."""
    try:
        yield
    except (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError) as e:
        raise DeepLError("DeepL'den beklenmeyen yanıt geldi.") from e


def _retry_delay(e: urllib.error.HTTPError, backoff: float | None) -> float | None:
    """Seconds to wait before trying again, or None to give up."""
    if backoff is None or e.code not in RETRY_CODES:
        return None
    value = e.headers.get("Retry-After") or "0"
    try:
        asked = float(value)
    except ValueError:
        try:  # the other allowed form is an HTTP date
            asked = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            asked = 0
    return None if asked > MAX_RETRY_WAIT else max(backoff, asked)


def _http_error_message(e: urllib.error.HTTPError, auth_key: str) -> str:
    try:
        detail = json.loads(e.read().decode()).get("message", "")
    except Exception:
        detail = ""
    known = {
        403: "API anahtarı geçersiz.",
        413: "Metin çok uzun.",
        429: "Çok fazla istek, biraz bekleyin.",
        456: "Aylık karakter kotası doldu.",
    }
    msg = known.get(e.code, f"DeepL API hatası ({e.code})")
    message = f"{msg} {detail}".strip()
    return message.replace(auth_key, "***") if auth_key else message
