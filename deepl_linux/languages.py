"""Language lists: the built-in ones, plus whatever newer codes the cached API list adds.

SOURCE and TARGET map an upper-case code to its Turkish name, in Turkish alphabetical order.
"""

import json
import os
import re
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from .api import DeepLClient, DeepLError

CACHE_FILE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "deepl-linux" / "languages.json"
CACHE_MAX_AGE = 7 * 24 * 3600  # seconds

# Languages usable both as source and as target.
_BOTH = {
    "ACE": "Açece", "AF": "Afrikaanca", "AN": "Aragonca", "AR": "Arapça", "AS": "Assamca",
    "AY": "Aymaraca", "AZ": "Azerbaycanca", "BA": "Başkurtça", "BE": "Belarusça", "BG": "Bulgarca",
    "BHO": "Bhojpuri", "BN": "Bengalce", "BR": "Bretonca", "BS": "Boşnakça", "CA": "Katalanca",
    "CEB": "Sebuano dili", "CKB": "Soranî Kürtçesi", "CS": "Çekçe", "CY": "Galce", "DA": "Danca",
    "DE": "Almanca", "EL": "Yunanca", "EN": "İngilizce", "EO": "Esperanto", "ES": "İspanyolca",
    "ET": "Estonca", "EU": "Baskça", "FA": "Farsça", "FI": "Fince", "FR": "Fransızca",
    "GA": "İrlandaca", "GL": "Galiçyaca", "GN": "Guarani dili", "GOM": "Konkanice", "GU": "Güceratça",
    "HA": "Hausaca", "HE": "İbranice", "HI": "Hintçe", "HR": "Hırvatça", "HT": "Haiti Kreyolu",
    "HU": "Macarca", "HY": "Ermenice", "ID": "Endonezce", "IG": "İgbo dili", "IS": "İzlandaca",
    "IT": "İtalyanca", "JA": "Japonca", "JV": "Cava dili", "KA": "Gürcüce", "KK": "Kazakça",
    "KMR": "Kurmancî Kürtçesi", "KO": "Korece", "KY": "Kırgızca", "LA": "Latince",
    "LB": "Lüksemburgca", "LMO": "Lombardca", "LN": "Lingala", "LT": "Litvanca", "LV": "Letonca",
    "MAI": "Maithili", "MG": "Malgaşça", "MI": "Maori dili", "MK": "Makedonca",
    "ML": "Malayalam dili", "MN": "Moğolca", "MR": "Marathi dili", "MS": "Malayca", "MT": "Maltaca",
    "MY": "Birmanca", "NB": "Norveççe", "NE": "Nepalce", "NL": "Felemenkçe", "OC": "Oksitanca",
    "OM": "Oromo dili", "PA": "Pencapça", "PAG": "Pangasinan dili", "PAM": "Pampanga dili",
    "PL": "Lehçe", "PRS": "Darice", "PS": "Peştuca", "PT": "Portekizce", "QU": "Keçuva dili",
    "RO": "Rumence", "RU": "Rusça", "SA": "Sanskritçe", "SCN": "Sicilyaca", "SK": "Slovakça",
    "SL": "Slovence", "SQ": "Arnavutça", "SR": "Sırpça", "ST": "Güney Sotho dili", "SU": "Sunda dili",
    "SV": "İsveççe", "SW": "Svahili dili", "TA": "Tamilce", "TE": "Telugu dili", "TG": "Tacikçe",
    "TH": "Tayca", "TK": "Türkmence", "TL": "Tagalogca", "TN": "Setsvana", "TR": "Türkçe",
    "TS": "Tsonga dili", "TT": "Tatarca", "UK": "Ukraynaca", "UR": "Urduca", "UZ": "Özbekçe",
    "VI": "Vietnamca", "WO": "Volofça", "XH": "Zosa dili", "YI": "Yidiş", "YUE": "Kantonca",
    "ZH": "Çince", "ZU": "Zuluca",
}

_TARGET_VARIANTS = {
    "DE-CH": "Almanca (İsviçre)", "EN-GB": "İngilizce (İngiliz)", "EN-US": "İngilizce (Amerikan)",
    "ES-419": "İspanyolca (Latin Amerika)", "FR-CA": "Fransızca (Kanada)",
    "PT-BR": "Portekizce (Brezilya)", "PT-PT": "Portekizce",
    "ZH-HANS": "Çince (basitleştirilmiş)", "ZH-HANT": "Çince (geleneksel)",
}

# Not offered as targets: EN, PT and ZH have regional versions; the others equal the generic code.
_NOT_TARGETS = {"EN", "PT", "ZH", "DE-DE", "ES-ES", "FR-FR"}

SOURCE = {"": "Dili algıla", **_BOTH}
TARGET = {c: n for c, n in _BOTH.items() if c not in _NOT_TARGETS} | _TARGET_VARIANTS

# Tesseract traineddata names for the OCR language picker.
OCR = {
    "eng": "İngilizce", "tur": "Türkçe", "deu": "Almanca", "fra": "Fransızca",
    "spa": "İspanyolca", "ita": "İtalyanca", "rus": "Rusça", "ara": "Arapça",
    "jpn": "Japonca", "kor": "Korece", "chi_sim": "Çince (basit)", "por": "Portekizce",
    "nld": "Felemenkçe", "pol": "Lehçe",
}

# q, w and x are not Turkish letters but occur in foreign names.
_RANK = {c: i for i, c in enumerate("abcçdefgğhıijklmnoöpqrsştuüvwxyz", 1)}


def _sort_key(item: tuple[str, str]) -> list[int]:
    """Turkish alphabetical order by name, without relying on the locale."""
    code, name = item
    if not code:
        return []  # "detect language" stays first
    name = name.translate(str.maketrans("Iİ", "ıi")).lower().translate(str.maketrans("âîû", "aiu"))
    return [_RANK.get(c, 0) for c in name]


def _valid(entry) -> bool:
    try:
        code, name = entry["code"], entry["name"]
        name.encode()  # a lone surrogate could not be shown
        return bool(name) and re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,4})?", code) is not None
    except (AttributeError, KeyError, TypeError, UnicodeEncodeError):
        return False


def _read_cache() -> list[dict]:
    """The usable entries of the cached API list; a missing or damaged file gives none."""
    try:
        data = json.loads(CACHE_FILE.read_bytes())
    except (OSError, ValueError, RecursionError):
        return []
    return [e for e in data if _valid(e)] if isinstance(data, list) else []


def _merge_cache() -> None:
    """Add the cached codes that are not built in, updating SOURCE and TARGET in place."""
    for entry in _read_cache():
        code = entry["code"].upper()
        name = SOURCE.get(code) or TARGET.get(code) or entry["name"]
        if entry.get("usable_as_source"):
            SOURCE.setdefault(code, name)
        if entry.get("usable_as_target") and code not in _NOT_TARGETS:
            TARGET.setdefault(code, name)
    for names in (SOURCE, TARGET):
        ordered = sorted(names.items(), key=_sort_key)
        names.clear()
        names.update(ordered)


def cache_is_stale() -> bool:
    try:
        age = time.time() - CACHE_FILE.stat().st_mtime
    except OSError:
        return True
    return not 0 <= age < CACHE_MAX_AGE or not _read_cache()


def refresh(api_key: str) -> None:
    """Fetch the API's list into the cache if it is old. It is used from the next start on.

    Blocks on the network, so run it in a background thread. Failures are ignored.
    """
    if not api_key or not cache_is_stale():
        return
    try:
        entries = [asdict(language) for language in DeepLClient(api_key).languages()]
        if entries:
            _write_cache(json.dumps(entries).encode())
    except (DeepLError, OSError):
        pass


def _write_cache(data: bytes) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CACHE_FILE.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, CACHE_FILE)
    finally:
        Path(tmp).unlink(missing_ok=True)  # already gone after a successful replace


_merge_cache()
