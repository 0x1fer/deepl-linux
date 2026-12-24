"""The user's glossary: terms kept locally and mirrored into one DeepL glossary.

The local file is the master copy. It also remembers, per DeepL account, the id of the
remote glossary and what was last sent to it.
"""

import hashlib
import json
import os
import re
import tempfile
import threading
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

from .api import DeepLError
from .config import DATA_DIR, base_lang

GLOSSARY_NAME = "deepl-linux"
MAX_BYTES = 1024  # DeepL's limit for one side of an entry, in UTF-8


class GlossaryError(Exception):
    pass


@dataclass(frozen=True)
class Term:
    source_lang: str  # base code, upper case, e.g. "EN"
    target_lang: str
    source: str
    target: str


def _clean(term: Term) -> Term:
    """The term as it is stored; raises GlossaryError if DeepL would not take it."""
    langs = [base_lang(term.source_lang), base_lang(term.target_lang)]
    if not all(re.fullmatch("[A-Z]{2,3}", code) for code in langs):
        raise GlossaryError("Terimin kaynak ve hedef dili seçilmeli.")
    if langs[0] == langs[1]:
        raise GlossaryError("Kaynak ve hedef dil farklı olmalı.")
    texts = [term.source.strip(), term.target.strip()]
    for text in texts:
        if not text:
            raise GlossaryError("Terim boş olamaz.")
        # Control characters, surrogates, line and paragraph separators.
        if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in text):
            raise GlossaryError("Terim sekme, satır sonu veya denetim karakteri içeremez.")
        if len(text.encode()) > MAX_BYTES:
            raise GlossaryError("Terim çok uzun.")
    return Term(*langs, *texts)


def _put(terms: list[Term], term: Term) -> None:
    """Add the term, or replace the one with the same languages and source."""
    for i, old in enumerate(terms):
        if (old.source_lang, old.target_lang, old.source) == (term.source_lang, term.target_lang, term.source):
            terms[i] = term
            return
    terms.append(term)


def _digest(entries: str) -> str:
    return hashlib.sha256(entries.encode()).hexdigest()


def _account_of(key: str) -> str:
    """Only a digest of the key is stored, to tell the accounts apart."""
    key = key.strip()  # as DeepLClient does
    return hashlib.sha256(key.encode(errors="surrogatepass")).hexdigest()[:16] if key else ""


def _dictionary(pair: str, entries: str) -> dict:
    source, target = pair.lower().split("-")
    return {"source_lang": source, "target_lang": target, "entries": entries, "entries_format": "tsv"}


class Glossary:
    def __init__(self, path=None):
        self.path = Path(path or DATA_DIR / "glossary.json")
        self.revision = 0  # grows with every change at DeepL and with a change of account
        # The file could not be read completely: what DeepL has is left alone until the user
        # changes the glossary.
        self.damaged = False
        self._lock = threading.Lock()       # the terms, the accounts and the file
        self._sync_lock = threading.Lock()  # two syncs at once could create two glossaries
        self._terms: list[Term] = []
        self._accounts: dict[str, dict] = {}  # key digest -> {"id": str, "synced": {pair: digest}}
        self._account = ""  # key digest of the active account
        self._saved_account = ""  # the one the file names
        self._chosen = False  # use_key() decides the active account, not sync()
        self._load()

    # ----- local terms

    @property
    def terms(self) -> list[Term]:
        return list(self._terms)

    def add(self, term: Term) -> None:
        term = _clean(term)
        with self._lock:
            terms = list(self._terms)
            _put(terms, term)
            self._replace_terms(terms)

    def remove(self, term: Term) -> None:
        with self._lock:
            if term in self._terms:
                self._replace_terms([t for t in self._terms if t != term])

    def _replace_terms(self, terms: list[Term]) -> None:
        old, self._terms = self._terms, terms
        damaged, self.damaged = self.damaged, False  # the user has taken over
        try:
            self._save()
        except OSError as e:
            self._terms, self.damaged = old, damaged
            raise GlossaryError(f"Sözlük kaydedilemedi: {e.strerror or e}") from e

    # ----- state

    @property
    def pending(self) -> bool:
        """Whether there are changes DeepL has not received."""
        with self._lock:
            synced = self._accounts.get(self._account, {}).get("synced", {})
            return {pair: _digest(e) for pair, e in self._dictionaries().items()} != synced

    @property
    def request_id(self) -> str:
        """The glossary_id to translate with, or ""."""
        with self._lock:
            return self._accounts.get(self._account, {}).get("id", "") if self._terms else ""

    def _dictionaries(self) -> dict[str, str]:
        """Language pair ("EN-TR") -> its entries as TSV."""
        pairs: dict[str, list[str]] = {}
        for t in self._terms:
            pairs.setdefault(f"{t.source_lang}-{t.target_lang}", []).append(f"{t.source}\t{t.target}")
        # Sorted, so that the order of editing does not count as a change.
        return {pair: "\n".join(sorted(lines)) for pair, lines in pairs.items()}

    # ----- DeepL

    def use_key(self, key: str) -> None:
        """Make the account of this key the active one, without going on the network.

        From then on a sync with another key only updates the record of its own account.
        """
        with self._lock:
            self._chosen = True
            self._switch(_account_of(key))

    def _switch(self, account: str) -> None:
        """Call with the lock held."""
        if account != self._account:
            if self._account:  # nothing was translated with the glossary of "no account"
                self.revision += 1
            self._account = account

    def sync(self, client) -> None:
        """Bring the glossary at DeepL up to date. Blocks on the network; raises DeepLError."""
        with self._sync_lock:
            if self.damaged:
                return
            account = _account_of(client.auth_key)
            with self._lock:
                if not self._chosen:
                    self._switch(account)
                state = self._accounts.get(account, {})
                glossary_id, synced = state.get("id", ""), dict(state.get("synced", {}))
                wanted = self._dictionaries()
            self._remember(account, glossary_id, synced)
            if not wanted:
                if glossary_id:
                    self._delete(client, glossary_id)
                    self._remember(account, "", {})
            elif not glossary_id:
                self._create(client, account, wanted)
            else:
                try:
                    self._update(client, account, glossary_id, synced, wanted)
                except DeepLError as e:
                    if e.code != 404:
                        raise
                    # It may be just one dictionary that is missing: do not leave a second glossary.
                    self._delete(client, glossary_id)
                    self._remember(account, "", {})
                    self._create(client, account, wanted)

    def _create(self, client, account: str, wanted: dict[str, str]) -> None:
        glossary_id = client.create_glossary(GLOSSARY_NAME, [_dictionary(*item) for item in wanted.items()])
        self._remember(account, glossary_id, {pair: _digest(e) for pair, e in wanted.items()})

    def _update(self, client, account: str, glossary_id: str, synced: dict, wanted: dict[str, str]) -> None:
        for pair, entries in wanted.items():
            if synced.get(pair) != _digest(entries):
                client.replace_dictionary(glossary_id, _dictionary(pair, entries))
                synced[pair] = _digest(entries)
                self._remember(account, glossary_id, dict(synced))
        for pair in [p for p in synced if p not in wanted]:
            client.delete_dictionary(glossary_id, *pair.lower().split("-"))
            del synced[pair]
            self._remember(account, glossary_id, dict(synced))

    @staticmethod
    def _delete(client, glossary_id: str) -> None:
        try:
            client.delete_glossary(glossary_id)
        except DeepLError as e:
            if e.code != 404:  # 404: already gone
                raise

    def _remember(self, account: str, glossary_id: str, synced: dict) -> None:
        state = {"id": glossary_id, "synced": dict(synced)}  # the caller goes on changing its own
        with self._lock:
            old = self._accounts.get(account)
            if old == state and self._account == self._saved_account:
                return
            # Counted before saving: DeepL has changed even if the file cannot be written.
            if state != (old or {"id": "", "synced": {}}):
                self.revision += 1
            self._accounts[account] = state
            try:
                self._save()
            except OSError as e:
                raise DeepLError(f"Sözlük kaydedilemedi: {e.strerror or e}") from e

    # ----- file

    def _save(self) -> None:
        data = {"terms": [asdict(t) for t in self._terms], "account": self._account,
                "accounts": self._accounts}
        if self.damaged:
            data["damaged"] = True
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")  # mode 0600
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(json.dumps(data, indent=2).encode())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._saved_account = self._account
        finally:
            Path(tmp).unlink(missing_ok=True)  # already gone after a successful replace

    def _load(self) -> None:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return
        except OSError:
            self._give_up_on_file()
            return
        try:
            raw = json.loads(data.decode())
            items, accounts = raw["terms"], raw.get("accounts", {})
            if not isinstance(items, list) or not isinstance(accounts, dict):
                raise TypeError("glossary")
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
            self._give_up_on_file()
            return
        damaged = False
        for item in items:
            try:
                _put(self._terms, _clean(Term(**item)))
            except (AttributeError, TypeError, GlossaryError):
                damaged = True
        for account, state in accounts.items():
            if (isinstance(state, dict) and isinstance(state.get("id"), str)
                    and isinstance(state.get("synced"), dict)
                    and all(re.fullmatch("[A-Z]{2,3}-[A-Z]{2,3}", pair)
                            and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
                            for pair, digest in state["synced"].items())):
                self._accounts[account] = {"id": state["id"], "synced": state["synced"]}
            else:
                damaged = True
        if isinstance(raw.get("account"), str):
            self._account = self._saved_account = raw["account"]
        self.damaged = bool(raw.get("damaged"))  # found out before this start
        if damaged:
            self._give_up_on_file()

    def _give_up_on_file(self) -> None:
        """Set the damaged file aside and note the damage in a new one, for the next start."""
        self.damaged = True
        if self._set_aside():
            try:
                self._save()
            except OSError:
                pass  # the next change tries again

    def _set_aside(self) -> bool:
        """Keep a file that cannot be used, instead of overwriting it later."""
        backup = self.path.with_name(self.path.name + ".bak")
        try:
            os.replace(self.path, backup)
        except OSError:
            return False
        try:
            backup.chmod(0o600)
        except OSError:
            pass
        return True
