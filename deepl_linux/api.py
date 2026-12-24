"""Minimal client for the official DeepL API (https://developers.deepl.com)."""

import http.client
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path

FREE_HOST = "https://api-free.deepl.com"
PRO_HOST = "https://api.deepl.com"
TIMEOUT = 20
DOCUMENT_TIMEOUT = 300  # seconds; sending or fetching a whole file takes longer
RETRY_CODES = {429, 500, 503, 504, 529}
# For requests that must not be repeated once the server may have acted on them.
SAFE_RETRY_CODES = {429}
RETRY_DELAYS = (1, 2)  # seconds; one entry per retry
MAX_RETRY_WAIT = 30    # if the server asks for longer, report the error instead
DOCUMENT_STATES = ("queued", "translating", "done", "error")


class DeepLError(Exception):
    def __init__(self, message: str = "", code: int | None = None):
        super().__init__(message)
        self.code = code  # HTTP status, if the server answered with one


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


@dataclass
class Document:
    id: str
    key: str


@dataclass
class DocumentStatus:
    status: str  # one of DOCUMENT_STATES
    seconds_remaining: int | None
    billed_characters: int | None
    message: str


def host_for_key(key: str) -> str:
    # Free-tier keys end with ":fx".
    return FREE_HOST if key.strip().endswith(":fx") else PRO_HOST


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the Authorization header on to wherever a redirect points."""

    def redirect_request(self, *_):
        return None  # the 3xx answer is then raised as HTTPError


_opener = urllib.request.build_opener(_NoRedirect)


def _read_json(resp):
    if resp.status == 204:  # e.g. after DELETE
        return None
    return json.loads(resp.read().decode())


class DeepLClient:
    def __init__(self, auth_key: str):
        self.auth_key = auth_key.strip()
        # DEEPL_API_HOST points the client at another server (e.g. a local mock for testing).
        self.host = os.environ.get("DEEPL_API_HOST") or host_for_key(self.auth_key)

    def _request(self, method: str, path: str, body: dict | None = None, query: dict | None = None, *,
                 data: bytes | None = None, content_type: str = "application/json",
                 retry: set[int] = RETRY_CODES, timeout: float = TIMEOUT, read=_read_json):
        """Return what `read` makes of the answer. Every failure is raised as DeepLError.

        The request body is either `body`, sent as JSON, or the ready-made `data`.
        """
        # Checked here because http.client's own error message would contain the key.
        if not (self.auth_key.isascii() and self.auth_key.isprintable()):
            raise DeepLError("API anahtarı geçersiz karakter içeriyor.")
        try:
            url = self.host + path
            if query:
                url += "?" + urllib.parse.urlencode(query)
            if body is not None:
                data = json.dumps(body).encode()
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", f"DeepL-Auth-Key {self.auth_key}")
            req.add_header("User-Agent", "deepl-linux/0.1")
            if data is not None:
                req.add_header("Content-Type", content_type)
            return self._send(req, retry, timeout, read)
        except DeepLError:
            raise
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise DeepLError("Bağlantı zaman aşımına uğradı.") from e
            raise DeepLError(f"Bağlantı hatası: {e.reason}") from e
        except TimeoutError as e:
            raise DeepLError("Bağlantı zaman aşımına uğradı.") from e
        except (OSError, http.client.HTTPException) as e:
            raise DeepLError(f"Bağlantı hatası: {e}") from e
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise DeepLError("DeepL'den geçersiz yanıt geldi.") from e
        except Exception as e:
            raise DeepLError(f"Beklenmeyen hata: {type(e).__name__}") from e

    def _send(self, req: urllib.request.Request, retry: set[int], timeout: float, read):
        for backoff in (*RETRY_DELAYS, None):
            try:
                with _opener.open(req, timeout=timeout) as resp:
                    return read(resp)
            except urllib.error.HTTPError as e:
                delay = _retry_delay(e, backoff) if e.code in retry else None
                message = _http_error_message(e, self.auth_key) if delay is None else ""
                e.close()
                if delay is None:
                    raise DeepLError(message, e.code) from e
                time.sleep(delay)

    def translate(self, text: str, target_lang: str, source_lang: str | None = None,
                  formality: str | None = None, context: str = "", glossary_id: str = "") -> Translation:
        try:  # json.dumps would pass a lone surrogate on to the server
            text.encode()
            context.encode()
        except UnicodeEncodeError as e:
            raise DeepLError("Metin geçersiz karakter içeriyor.") from e
        body = {"text": [text], "target_lang": target_lang}
        if source_lang:
            body["source_lang"] = source_lang
        if formality and formality != "default":
            body["formality"] = formality
        if context:
            body["context"] = context
        # "skip": a glossary without entries for this language pair is not an error.
        extra = {"glossary_id": glossary_id, "customizations": {"on_no_match": "skip"}} if glossary_id else {}
        try:
            result = self._request("POST", "/v2/translate", body | extra)
        except DeepLError as e:
            if not (glossary_id and e.code == 404):  # 404: the glossary was deleted, translate without it
                raise
            result = self._request("POST", "/v2/translate", body)
        with _parsing():
            t = result["translations"][0]
            if not isinstance(t["text"], str):
                raise TypeError("text")
            t["text"].encode()  # a lone surrogate cannot be shown, copied or stored
            return Translation(t["text"], str(t.get("detected_source_language") or ""))

    # ----- documents

    def upload_document(self, path, target_lang: str, source_lang: str | None = None,
                        formality: str | None = None, glossary_id: str = "",
                        content: bytes | None = None) -> Document:
        """With `content` the file is not read; `path` then only gives it its name."""
        path = Path(path)
        if content is None:
            try:
                content = path.read_bytes()
            except OSError as e:
                raise DeepLError(f"Dosya okunamadı: {e.strerror or e}") from e
        fields = {"target_lang": target_lang}
        if source_lang:
            fields["source_lang"] = source_lang
            if glossary_id:  # document translation accepts a glossary only with a source language
                fields["glossary_id"] = glossary_id
        if formality and formality != "default":
            fields["formality"] = formality
        data, content_type = _multipart(fields, path.name, content)
        try:
            # Every accepted upload is billed, so an unclear failure must not send it again.
            result = self._request("POST", "/v2/document", data=data, content_type=content_type,
                                   retry=SAFE_RETRY_CODES, timeout=DOCUMENT_TIMEOUT)
        except DeepLError as e:
            if e.code != 413:
                raise
            raise DeepLError("Dosya çok büyük.", e.code) from e
        with _parsing():
            return Document(_string(result["document_id"]), _string(result["document_key"]))

    def document_status(self, document: Document) -> DocumentStatus:
        result = self._request("POST", _document_path(document), {"document_key": document.key})
        with _parsing():
            status = result["status"]
            if status not in DOCUMENT_STATES:
                raise ValueError("status")
            seconds, billed = result.get("seconds_remaining"), result.get("billed_characters")
            message = str(result.get("message") or result.get("error_message") or "")
            return DocumentStatus(status, None if seconds is None else int(seconds),
                                  None if billed is None else int(billed), _hide(message, self.auth_key))

    def download_document(self, document: Document, destination: Path) -> None:
        """Save the translated file. An existing file is never overwritten.

        The server hands the result out only once, so everything that can be checked
        is checked before asking, and a downloaded file is never thrown away.
        """
        destination = Path(destination)
        if os.path.lexists(destination):
            raise DeepLError(f"Hedef dosya zaten var: {destination}")
        try:
            fd, name = tempfile.mkstemp(dir=destination.parent, prefix=".deepl-", suffix=".part")
        except OSError as e:
            raise DeepLError(f"Dosya yazılamadı: {e.strerror or e}") from e
        partial, complete = Path(name), False
        try:
            with os.fdopen(fd, "wb") as f:
                self._request("POST", _document_path(document) + "/result", {"document_key": document.key},
                              timeout=DOCUMENT_TIMEOUT, read=lambda resp: _save(resp, f))
            complete = True
            _move_without_overwriting(partial, destination)
        except FileExistsError as e:
            raise DeepLError(f"Hedef dosya zaten var. Çeviri burada saklandı: {partial}") from e
        except OSError as e:
            raise DeepLError(f"Dosya yazılamadı: {e.strerror or e}. Çeviri burada saklandı: {partial}") from e
        finally:
            if not complete:
                partial.unlink(missing_ok=True)

    # ----- glossaries

    def create_glossary(self, name: str, dictionaries: list[dict]) -> str:
        """Return the id of the new glossary."""
        # A repeated request could leave a second glossary behind.
        result = self._request("POST", "/v3/glossaries", {"name": name, "dictionaries": dictionaries},
                               retry=SAFE_RETRY_CODES)
        with _parsing():
            return _string(result["glossary_id"])

    def replace_dictionary(self, glossary_id: str, dictionary: dict) -> None:
        self._request("PUT", _glossary_path(glossary_id) + "/dictionaries", dictionary)

    def delete_dictionary(self, glossary_id: str, source_lang: str, target_lang: str) -> None:
        self._request("DELETE", _glossary_path(glossary_id) + "/dictionaries",
                      query={"source_lang": source_lang, "target_lang": target_lang})

    def delete_glossary(self, glossary_id: str) -> None:
        self._request("DELETE", _glossary_path(glossary_id))

    # ----- account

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


def _string(value) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("string")
    return value


def _document_path(document: Document) -> str:
    return "/v2/document/" + urllib.parse.quote(document.id, safe="")


def _glossary_path(glossary_id: str) -> str:
    return "/v3/glossaries/" + urllib.parse.quote(glossary_id, safe="")


def _multipart(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    """A multipart/form-data body with the file last, and its Content-Type."""
    boundary = uuid.uuid4().hex
    # A quote or line break in the name would end the header and start another one.
    filename = re.sub(r'[\x00-\x1f\x7f"\\]', "_", filename)
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields.items()]
    header = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
              "Content-Type: application/octet-stream\r\n\r\n")
    # "replace": Linux file names need not be valid UTF-8.
    parts += [header.encode(errors="replace"), content, f"\r\n--{boundary}--\r\n".encode()]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _save(resp, f) -> None:
    """Copy the answer into the file, telling network failures from disk failures."""
    while chunk := resp.read(65536):
        try:
            f.write(chunk)
        except OSError as e:
            raise DeepLError(f"Dosya yazılamadı: {e.strerror or e}") from e
    # http.client does not complain when a chunked read ends before Content-Length.
    if resp.length:
        raise DeepLError("İndirme yarıda kesildi.")
    try:
        f.flush()
    except OSError as e:
        raise DeepLError(f"Dosya yazılamadı: {e.strerror or e}") from e


def _move_without_overwriting(source: Path, destination: Path) -> None:
    """Like a rename, but raises FileExistsError instead of replacing a file."""
    try:
        os.link(source, destination)  # atomic
    except FileExistsError:
        raise
    except OSError:  # a file system without hard links
        with open(source, "rb") as src, open(destination, "xb") as dst:
            try:
                shutil.copyfileobj(src, dst)
                dst.flush()
            except OSError:
                destination.unlink(missing_ok=True)  # incomplete, and created just now
                raise
    source.unlink(missing_ok=True)


def _retry_delay(e: urllib.error.HTTPError, backoff: float | None) -> float | None:
    """Seconds to wait before trying again, or None to give up."""
    if backoff is None:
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


def _hide(message: str, auth_key: str) -> str:
    return message.replace(auth_key, "***") if auth_key else message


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
    return _hide(f"{msg} {detail}".strip(), auth_key)
