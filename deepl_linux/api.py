"""Minimal client for the official DeepL API (https://developers.deepl.com)."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

FREE_HOST = "https://api-free.deepl.com"
PRO_HOST = "https://api.deepl.com"
TIMEOUT = 20


class DeepLError(Exception):
    pass


@dataclass
class Translation:
    text: str
    detected_source_language: str


@dataclass
class Language:
    code: str
    name: str
    supports_formality: bool = False


def host_for_key(key: str) -> str:
    # Free-tier keys end with ":fx".
    return FREE_HOST if key.strip().endswith(":fx") else PRO_HOST


class DeepLClient:
    def __init__(self, auth_key: str):
        self.auth_key = auth_key.strip()
        # DEEPL_API_HOST points the client at another server (e.g. a local mock for testing).
        self.host = os.environ.get("DEEPL_API_HOST") or host_for_key(self.auth_key)

    def _request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = self.host + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"DeepL-Auth-Key {self.auth_key}")
        req.add_header("User-Agent", "deepl-linux/0.1")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            raise DeepLError(_http_error_message(e)) from e
        except urllib.error.URLError as e:
            raise DeepLError(f"Bağlantı hatası: {e.reason}") from e

    def translate(self, text: str, target_lang: str, source_lang: str | None = None,
                  formality: str | None = None) -> Translation:
        body = {"text": [text], "target_lang": target_lang}
        if source_lang:
            body["source_lang"] = source_lang
        if formality and formality != "default":
            body["formality"] = formality
        result = self._request("POST", "/v2/translate", body)
        t = result["translations"][0]
        return Translation(t["text"], t.get("detected_source_language", ""))

    def languages(self, kind: str = "target") -> list[Language]:
        result = self._request("GET", "/v2/languages", query={"type": kind})
        return [Language(l["language"], l["name"], l.get("supports_formality", False)) for l in result]

    def usage(self) -> tuple[int, int]:
        result = self._request("GET", "/v2/usage")
        return result.get("character_count", 0), result.get("character_limit", 0)


def _http_error_message(e: urllib.error.HTTPError) -> str:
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
    return f"{msg} {detail}".strip()
