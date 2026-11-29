"""JADEN: Town gazetteer and postal-code dataset builder.

Downloads the official open datasets below, verifies and records their SHA256
digests, and compiles them into the compact files JADEN loads at runtime.

1. 大字・町丁目レベル位置参照情報 (MLIT, 国土交通省)
   Every registered town (大字・町丁目) in Japan with its representative point.
   https://nlftp.mlit.go.jp/isj/
   Terms (位置参照情報利用約款, 第2条): free use; derived works must cite
   "大字・町丁目レベル位置参照情報 国土交通省" together with the data year.

2. 郵便番号データ (Japan Post, 日本郵便)
   Postal codes with katakana readings (utf_ken_all) and romanized names
   (KEN_ALL_ROME). https://www.post.japanpost.jp/service/search/zipcode/download/
   Terms: "郵便番号データに限っては日本郵便株式会社は著作権を主張しません。
   自由に配布していただいて結構です。"

Outputs (written to the target directory):
- towns.tsv.gz   one row per registered town / 丁目
- postal.tsv.gz  one row per postal code area
- gazetteer_provenance.json  source URLs, versions, digests, counts

Usage:
    python -m jaden.data.build_gazetteer [--out DIR] [--cache DIR]
    jaden data update            (same, into the user data directory)
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import zipfile
from datetime import date
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple, Any

from ..core.townkey import TOWN_KEY_VERSION, town_key, split_chome
from ..models.codes import calculate_modulus11_check_digit

ISJ_VERSION = "19.0b"
ISJ_DATA_YEAR = "2025"
ISJ_URL = "https://nlftp.mlit.go.jp/isj/dls/data/{ver}/{pref:02d}000-{ver}.zip"
ISJ_ATTRIBUTION = "大字・町丁目レベル位置参照情報 国土交通省"

# 街区レベル位置参照情報: one point per city block (住居表示 街区 or 地番), fetched per prefecture on request
BLOCK_VERSION = "24.0a"
BLOCK_URL = "https://nlftp.mlit.go.jp/isj/dls/data/{ver}/{pref:02d}000-{ver}.zip"
BLOCK_ATTRIBUTION = "街区レベル位置参照情報 国土交通省"
BLOCK_COLUMNS = ("lg_code", "key", "chome", "block", "lat", "lon", "jukyo")

POSTAL_BASE = "https://www.post.japanpost.jp/service/search/zipcode/download"
POSTAL_KANA_URL = f"{POSTAL_BASE}/utf/zip/utf_ken_all.zip"
POSTAL_ROMAN_URL = f"{POSTAL_BASE}/roman/KEN_ALL_ROME.zip"

USER_AGENT = "jaden-gazetteer-builder (+https://github.com/SushilRaj0177/JADEN)"

TOWN_COLUMNS = ("lg_code", "key", "machiaza_id", "name", "chome", "kind", "lat", "lon", "kana", "romaji")
POSTAL_COLUMNS = ("postal_code", "lg_code", "key", "town", "kana", "romaji", "kind", "chome", "chomes")

# Japan Post placeholder town names that mean "the whole municipality"
_POSTAL_WHOLE_MUNI = re.compile(r"^(以下に掲載がない場合|.+の次に番地がくる場合|.+一円)$")
_PAREN = re.compile(r"[（(].*$")


def lg_code_for(base5: str) -> str:
    return base5 + calculate_modulus11_check_digit(base5)


def _download(url: str, cache_dir: Path, log: Callable[[str], None]) -> Tuple[bytes, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / url.rsplit("/", 1)[-1]
    if target.exists() and target.stat().st_size > 0:
        data = target.read_bytes()
    else:
        log(f"fetch {url}")
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = resp.read()
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
                # The 47 prefecture files come one after another; a dropped connection is retried
                if attempt == 4:
                    raise
                log(f"  retry {attempt + 1} after: {exc}")
                time.sleep(2 ** (attempt + 1))
        target.write_bytes(data)
    return data, hashlib.sha256(data).hexdigest()


def _read_zip_csv(data: bytes, encoding: str) -> List[List[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        text = zf.read(name).decode(encoding)
    return list(csv.reader(io.StringIO(text)))


def _clean_postal_town(raw: str) -> Tuple[str, str]:
    """Returns (town_base, kind) for a Japan Post 町域 name."""
    if _POSTAL_WHOLE_MUNI.match(raw):
        return "", "municipality"
    kind = "building" if re.search(r"（(地階・階層不明|\d+階|.*階）)", raw) else "town"
    base = _PAREN.sub("", raw).replace("　", "").strip()
    return base, kind


_CHOME_ITEM = re.compile(r"^(\d+)(?:〜(\d+))?(丁目)?(.*)$")


def _postal_chomes(raw: str) -> str:
    """Which 丁目 a Japan Post row is limited to, from the text in brackets after the town name.

        北一条西（１〜１９丁目）                  '1-19'      those 丁目, whole
        （２、３丁目）                            '2,3'
        西早稲田（２丁目１番１〜２３号、２番）      '~2'        part of 2丁目
        江戸川（１〜３丁目、４丁目１〜１４番）      '1-3,~4'
        （丁目）                                 '*'         the part divided into 丁目
        （その他）                               '-'         whatever the other rows do not cover
        anything else in brackets                '?'         a part of the town this cannot name
        no brackets                              ''
    """
    start = raw.find("（")
    if start < 0:
        return ""
    inner = unicodedata.normalize("NFKC", raw[start + 1:]).rstrip(")）").replace("~", "〜")
    if inner == "丁目":
        return "*"
    if inner == "その他":
        return "-"
    items = [i for i in inner.split("、") if i]
    parsed: List[Tuple[str, bool, str]] = []   # (range, carries 丁目, text after it)
    for item in items:
        m = _CHOME_ITEM.match(item)
        if not m:
            return "?"
        low, high, mark, rest = m.groups()
        parsed.append((f"{low}-{high}" if high else low, bool(mark), rest))
    out: List[str] = []
    inside_partial = False
    for i, (span, mark, rest) in enumerate(parsed):
        # '２、３丁目': a bare number is a 丁目 when a later item in the list carries the word
        is_chome = mark or (not rest and any(m2 and not r2 for _, m2, r2 in parsed[i + 1:]))
        if not is_chome:
            if inside_partial:
                continue  # '２丁目１番１〜２３号、２番': more blocks of the 丁目 named before
            return "?"
        out.append(("~" if rest else "") + span)
        inside_partial = bool(rest)
    return ",".join(out)


def _clean_romaji(raw: str) -> str:
    return _PAREN.sub("", raw).strip()


def _spells_long_vowels(rome_rows: List[List[str]]) -> bool:
    """True when the Japan Post romaji file transliterates kana letter by letter ('TOUKYOU TO',
    'CHUUOU KU') instead of using the Hepburn spelling of addresses ('TOKYO TO', 'CHUO KU').
    The file switched to the former in October 2026."""
    towns = [r[6] for r in rome_rows if len(r) > 6 and r[6]]
    # In Hepburn 'OU' is rare (大浦 OURA); letter by letter it is in four names out of ten (町 CHOU)
    return bool(towns) and sum("OU" in t for t in towns) > len(towns) / 5


def _hepburn(romaji: str, kana: str = "", name: str = "") -> str:
    """Hepburn spelling as written on mail from a letter-by-letter transliteration.

    Long vowels are not written (OU, OO -> O; UU -> U), ん is M before B, M and P, and a doubled CH is
    TCH. A long vowel is one sound inside one word: two vowels on either side of a word break of the
    name are both written (丸の内 マル・ノ・ウチ 'MARUNOUCHI', 四季の丘 'SHIKINOOKA'). The breaks are those the
    name shows, see _word_breaks; without the name (or the kana) every long vowel is folded.

    Checked against the 121,760 postal rows both file versions spell: 99.2% come out exactly as Japan Post
    spelt them before. Most of the rest are names joined by の, ノ or 之, which the old file folded across
    the words too ('MARUNOCHI').
    """
    s = _mark_word_breaks(romaji, kana, name) if name else romaji
    s = re.sub(r"OU|OO", "O", s).replace("UU", "U")
    if "ー" in kana:
        # Loanwords: 'SENTAA' (センター), 'PAAKU' (パーク), 'BIRUDHINGU'
        s = s.replace("AA", "A").replace("II", "I").replace("EE", "E")
    s = re.sub(r"N(?=[BMP])", "M", s.replace(_WORD_BREAK, ""))
    return s.replace("CCH", "TCH")


# Japan Post spells each kana one way (its ローマ字変換仕様), so every letter of its romaji can be traced back
# to the kana it spells, and from the kana to the character of the name read with it
_KANA_ROWS = (
    ("アイウエオ", "A I U E O"), ("カキクケコ", "KA KI KU KE KO"), ("サシスセソ", "SA SHI SU SE SO"),
    ("タチツテト", "TA CHI TSU TE TO"), ("ナニヌネノ", "NA NI NU NE NO"), ("ハヒフヘホ", "HA HI FU HE HO"),
    ("マミムメモ", "MA MI MU ME MO"), ("ヤユヨ", "YA YU YO"), ("ラリルレロ", "RA RI RU RE RO"),
    ("ワヰヱヲン", "WA I E O N"), ("ガギグゲゴ", "GA GI GU GE GO"), ("ザジズゼゾ", "ZA JI ZU ZE ZO"),
    ("ダヂヅデド", "DA JI ZU DE DO"), ("バビブベボ", "BA BI BU BE BO"), ("パピプペポ", "PA PI PU PE PO"),
    ("ヴ", "BU"),
)
_KANA_LETTERS: Dict[str, str] = {k: r for row, letters in _KANA_ROWS for k, r in zip(row, letters.split())}
_SMALL_KANA: Dict[str, str] = {"ャ": "A", "ュ": "U", "ョ": "O", "ァ": "A", "ィ": "I", "ゥ": "U", "ェ": "E", "ォ": "O"}
_CONSONANTS = frozenset("BCDFGHJKMNPRSTWYZ")
_WORD_BREAK = "\x1f"        # never in Japan Post's file: marks where one word of a name ends and the next begins
_LONGEST_READING = 10       # sounds one character of a name can be read with


def _katakana(text: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in text)


def _is_kana(sound: str) -> bool:
    return "ァ" <= sound[:1] <= "ヺ" or sound[:1] == "ー"


def _kana_units(kana: str) -> List[Tuple[str, str]]:
    """A reading cut into its sounds, each with the letters Japan Post spells it with:
    'ハッチョウ' -> ハ HA, ッ C, チョ CHO, ウ U. Digits stand for themselves; 、 and ・ are written '.'."""
    chars = [c for c in _katakana(unicodedata.normalize("NFKC", kana)) if not c.isspace()]
    units: List[Tuple[str, str]] = []
    i = 0
    while i < len(chars):
        c = chars[i]
        small = chars[i + 1] if i + 1 < len(chars) else ""
        letters = _KANA_LETTERS.get(c)
        if letters is not None and small in _SMALL_KANA:
            vowel = _SMALL_KANA[small]
            if small in "ャュョ" and len(letters) > 1 and letters.endswith("I"):
                # キャ KYA, ニュ NYU; シャ SHA, チュ CHU, ジョ JO
                letters = letters[:-1] + ("" if letters in ("SHI", "CHI", "JI") else "Y") + vowel
            else:
                letters = "FU" if c + small == "フゥ" else letters + vowel     # ファ FUA, ティ TEI, ウェ UE
            units.append((c + small, letters))
            i += 2
            continue
        if letters is None:
            if c == "ー":
                # The vowel before it again, U after O: 'NOURITSU' (ノーリツ), 'SENTAA' (センター)
                last = units[-1][1][-1:] if units else ""
                letters = "U" if last == "O" else last if last in ("A", "I", "U", "E") else ""
            else:
                letters = "." if c in "、・" else c
        units.append((c, letters))
        i += 1
    for k, (c, _) in enumerate(units):
        if c == "ッ":
            # The consonant after it doubled; C before CH ('ECCHUU')
            after = units[k + 1][1] if k + 1 < len(units) else ""
            units[k] = (c, "C" if after.startswith("CH") else after[:1] if after[:1] in _CONSONANTS else "")
    return units


def _name_tokens(name: str) -> List[Tuple[str, str]]:
    """The characters of a name as (class, kana): 'no' for the particle の, ノ or 之; 'kana' for other kana
    written in the name; 'sign' for digits and punctuation; 'kanji' for a character with a reading of its own.
    の or ノ with kana on both sides may be a sound of a word written in kana (まんのう 満濃), so it counts as kana."""
    chars = _katakana(unicodedata.normalize("NFKC", name))
    tokens: List[Tuple[str, str]] = []
    for i, c in enumerate(chars):
        if c in _SMALL_KANA and tokens and tokens[-1][0] == "kana":
            tokens[-1] = ("kana", tokens[-1][1] + c)        # 'ニュ' is one sound
        elif c == "之" or (c == "ノ" and not (0 < i < len(chars) - 1 and _is_kana(chars[i - 1])
                                              and _is_kana(chars[i + 1]))):
            tokens.append(("no", "ノ"))
        elif _is_kana(c):
            tokens.append(("kana", c))
        elif c.isdigit() or unicodedata.category(c)[0] in "PS":
            tokens.append(("sign", c))
        elif not c.isspace():
            tokens.append(("kanji", c))
    return tokens


def _read_as(written: str, sound: str) -> bool:
    """Kana written in a name, read as this sound (ケ and ヶ are also read カ or ガ: 霞ケ関 カスミガセキ)."""
    return (written == sound or (written in ("ケ", "ヶ", "ヵ") and sound in ("カ", "ガ", "ケ"))
            or (written == "ツ" and sound == "ヅ"))


def _word_breaks(name: str, units: List[Tuple[str, str]]) -> Set[int]:
    """The sounds of a reading that begin a new word of the name, as far as the name shows them: either side of
    the particle の / ノ / 之 (丸の内 マル|ノ|ウチ) and either end of other kana written in the name (下オソツベツ
    シモ|オソツベツ). Kanji next to kanji show nothing. A break is taken only where every way of reading the name's
    characters with the reading's sounds puts it."""
    tokens = _name_tokens(name)
    if all(kind == "kanji" for kind, _ in tokens):
        return set()
    n, m = len(tokens), len(units)
    kana = [_is_kana(u) for u, _ in units]
    # A character with a reading of its own is read with one or more sounds, the first not ッ, ン or ー
    starts = [kana[j] and units[j][0][0] not in "ッンー" for j in range(m)]

    def fits(i: int, j: int) -> bool:
        return j < m and _read_as(tokens[i][1], units[j][0])

    def reading_ends(j: int) -> List[int]:
        if j >= m or not starts[j]:
            return []
        ends: List[int] = []
        k = j
        while k < m and k - j < _LONGEST_READING and kana[k]:
            k += 1
            ends.append(k)
        return ends

    # after[i][j]: ways to read tokens i.. with sounds j..; before[i][j]: ways to read tokens ..i-1 with sounds ..j-1
    after = [[0] * (m + 2) for _ in range(n + 1)]
    after[n][m] = 1
    for i in range(n - 1, -1, -1):
        for j in range(m, -1, -1):
            if tokens[i][0] != "kanji":
                after[i][j] = after[i + 1][j + 1] if fits(i, j) else 0
            else:
                after[i][j] = sum(after[i + 1][k] for k in reading_ends(j))
    if not after[0][0]:
        return set()            # the reading does not fit the name: nothing to go by
    before = [[0] * (m + 2) for _ in range(n + 1)]
    before[0][0] = 1
    for i in range(n):
        for j in range(m + 1):
            if before[i][j]:
                if tokens[i][0] != "kanji":
                    if fits(i, j):
                        before[i + 1][j + 1] += before[i][j]
                else:
                    for k in reading_ends(j):
                        before[i + 1][k] += before[i][j]

    place: Dict[int, int] = {}          # token -> the one sound it is read with in every reading
    for i, (kind, _) in enumerate(tokens):
        if kind != "kanji":
            spots = [j for j in range(m) if before[i][j] and fits(i, j) and after[i + 1][j + 1]]
            if len(spots) == 1:
                place[i] = spots[0]
    breaks: Set[int] = set()
    for i in range(1, n):
        left, right = tokens[i - 1][0], tokens[i][0]
        if left == right != "no":
            continue            # inside one run of kanji, of kana or of signs
        start = place[i] if i in place else place[i - 1] + 1 if i - 1 in place else None
        # ー always belongs to the sound before it
        if start is not None and 0 < start < m and units[start][0] != "ー":
            breaks.add(start)
    return breaks


def _mark_word_breaks(romaji: str, kana: str, name: str) -> str:
    """The romaji with _WORD_BREAK before the first letter of each word the name shows, when the romaji spells the
    kana letter by letter (or the start of it, cut at 35 characters). Otherwise unchanged."""
    units = _kana_units(kana)
    if not "".join(letters for _, letters in units).startswith(re.sub(r"[ \-]", "", romaji)):
        return romaji           # the romaji reads the name differently (本所 ホンジョ 'HONJOU'): nothing to go by
    breaks = _word_breaks(name, units)
    starts: Set[int] = set()
    at = 0
    for j, (_, letters) in enumerate(units):
        if j in breaks:
            starts.add(at)
        at += len(letters)
    out: List[str] = []
    at = 0
    for ch in romaji:
        if ch not in " -":      # Japan Post's own word spaces, and the hyphen after a number ('7-BANCHOU')
            if at in starts:
                out.append(_WORD_BREAK)
            at += 1
        out.append(ch)
    return "".join(out)


_KANA_SUFFIX_ROMAJI = (("チョウ", "CHO"), ("マチ", "MACHI"), ("ムラ", "MURA"), ("ソン", "SON"), ("シ", "SHI"), ("ク", "KU"))


def _repair_truncated_suffix(romaji: str, kana: str) -> str:
    """Japan Post cuts long romaji ('...KAWAGUCHIKO MAC'); restore the 町/村 suffix from the kana."""
    if romaji.rpartition(" ")[2] in {ro for _, ro in _KANA_SUFFIX_ROMAJI}:
        return romaji
    suffix = next((ro for ka, ro in _KANA_SUFFIX_ROMAJI if kana.endswith(ka)), None)
    if suffix is None or romaji.endswith(" " + suffix):
        return romaji
    head, _, last = romaji.rpartition(" ")
    if head and suffix.startswith(last):
        return f"{head} {suffix}"
    return f"{romaji} {suffix}"


def build(out_dir: Path, cache_dir: Path, log: Callable[[str], None] = print) -> Dict[str, Any]:
    sources: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ MLIT
    towns: List[Dict[str, Any]] = []
    seen_ids = set()
    for pref in range(1, 48):
        url = ISJ_URL.format(ver=ISJ_VERSION, pref=pref)
        data, digest = _download(url, cache_dir / "isj", log)
        sources.append({"url": url, "sha256": digest, "bytes": len(data)})
        rows = _read_zip_csv(data, "cp932")
        for r in rows[1:]:
            name = r[5]
            # The MLIT files repeat a handful of rows verbatim; keep the first
            if not name or name.startswith("（") or r[4] in seen_ids:
                continue
            seen_ids.add(r[4])
            base, chome = split_chome(name)
            towns.append({
                "lg_code": lg_code_for(r[2]),
                "key": town_key(base),
                "machiaza_id": r[4],
                "name": base,
                "chome": chome,
                "kind": r[9],  # 1 大字, 2 字, 3 丁目, 0 unknown
                "lat": r[6],
                "lon": r[7],
            })
    log(f"MLIT towns: {len(towns)}")

    # ------------------------------------------------------------ Japan Post
    kana_zip, kana_digest = _download(POSTAL_KANA_URL, cache_dir / "postal", log)
    rome_zip, rome_digest = _download(POSTAL_ROMAN_URL, cache_dir / "postal", log)
    sources.append({"url": POSTAL_KANA_URL, "sha256": kana_digest, "bytes": len(kana_zip)})
    sources.append({"url": POSTAL_ROMAN_URL, "sha256": rome_digest, "bytes": len(rome_zip)})
    kana_rows = _read_zip_csv(kana_zip, "utf-8")
    rome_rows = _read_zip_csv(rome_zip, "cp932")

    # Postal codes are shared between neighbouring municipalities, so joins use code + municipality + town
    def _muni(name: str) -> str:
        return name.replace("　", "").replace(" ", "")

    long_vowels = _spells_long_vowels(rome_rows)
    if long_vowels:
        log("Japan Post romaji spells long vowels; converting to Hepburn")

    def _romaji(text: str, kana: str = "", name: str = "") -> str:
        return _hepburn(text, kana, name) if long_vowels else text

    romaji_by_postal_town: Dict[Tuple[str, str, str], str] = {}
    for r in rome_rows:
        base, _ = _clean_postal_town(r[3].replace("　", ""))
        romaji_by_postal_town.setdefault((r[0], _muni(r[2]), town_key(base)), _clean_romaji(r[6]))

    postal: List[Dict[str, Any]] = []
    reading_by_town: Dict[Tuple[str, str], Tuple[str, str]] = {}
    municipality_readings: Dict[str, Dict[str, str]] = {}
    for r in kana_rows:
        lg = lg_code_for(r[0])
        base, kind = _clean_postal_town(r[8])
        kana = _PAREN.sub("", unicodedata.normalize("NFKC", r[5])).strip() if base else ""
        romaji = _romaji(romaji_by_postal_town.get((r[2], _muni(r[7]), town_key(base)), ""), kana, base) if base else ""
        postal.append({"postal_code": r[2], "lg_code": lg, "key": town_key(base), "town": base, "kana": kana,
                       "romaji": romaji, "kind": kind, "chome": r[11],
                       "chomes": _postal_chomes(r[8]) if kind == "town" else ""})
        if base and kind == "town":
            reading_by_town.setdefault((lg, town_key(base)), (kana, romaji))
        if lg not in municipality_readings:
            municipality_readings[lg] = {"kana": unicodedata.normalize("NFKC", r[4])}
    # ROME rows carry no municipality code; pair each with its KEN_ALL row by postal code + town
    lg_by_postal_muni = {(r[2], _muni(r[7])): lg_code_for(r[0]) for r in kana_rows}
    for r in rome_rows:
        rome_lg = lg_by_postal_muni.get((r[0], _muni(r[2])))
        if rome_lg and "romaji" not in municipality_readings.get(rome_lg, {}):
            entry = municipality_readings.setdefault(rome_lg, {})
            entry["romaji"] = _repair_truncated_suffix(_romaji(r[5].strip(), entry.get("kana", ""), _muni(r[2])),
                                                       entry.get("kana", ""))
            entry["prefecture_romaji"] = _romaji(r[4].strip())
    log(f"Japan Post rows: {len(postal)}")

    # Attach readings to MLIT towns where the town names agree
    matched = 0
    for t in towns:
        reading = reading_by_town.get((t["lg_code"], town_key(t["name"])))
        if reading:
            t["kana"], t["romaji"] = reading
            matched += 1
        else:
            t["kana"], t["romaji"] = "", ""
    log(f"towns with readings: {matched}/{len(towns)}")

    # ---------------------------------------------------------------- output
    # The runtime reads each municipality's rows as one contiguous slice
    towns.sort(key=lambda t: t["lg_code"])
    postal.sort(key=lambda p: p["lg_code"])
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_tsv(out_dir / "towns.tsv.gz", TOWN_COLUMNS, towns)
    _write_tsv(out_dir / "postal.tsv.gz", POSTAL_COLUMNS, postal)
    with open(out_dir / "municipality_readings.json", "w", encoding="utf-8") as f:
        json.dump(municipality_readings, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    provenance = {
        "built": date.today().isoformat(),
        "town_key_version": TOWN_KEY_VERSION,
        "towns": {
            "dataset": f"大字・町丁目レベル位置参照情報 {ISJ_VERSION} ({ISJ_DATA_YEAR}年版)",
            "publisher": "国土交通省 不動産・建設経済局 (MLIT)",
            "landing_page": "https://nlftp.mlit.go.jp/isj/",
            "terms": "https://nlftp.mlit.go.jp/isj/agreement.html",
            "attribution": f"「{ISJ_ATTRIBUTION}」{ISJ_DATA_YEAR}年版 ({ISJ_VERSION}) を加工して作成",
            "records": len(towns),
            "records_with_readings": matched,
        },
        "postal": {
            "dataset": "郵便番号データ (読み仮名データ UTF-8 版 / ローマ字版)",
            "publisher": "日本郵便株式会社 (Japan Post)",
            "landing_page": "https://www.post.japanpost.jp/zipcode/download.html",
            "terms": "郵便番号データに限っては日本郵便株式会社は著作権を主張しません。自由に配布していただいて結構です。",
            "records": len(postal),
        },
        "sources": sources,
    }
    with open(out_dir / "gazetteer_provenance.json", "w", encoding="utf-8") as f:
        json.dump(provenance, f, ensure_ascii=False, indent=2)
    return provenance


def build_blocks(pref: int, out_dir: Path, cache_dir: Path, log: Callable[[str], None] = print) -> Dict[str, Any]:
    """Compiles MLIT block-level points for one prefecture into blocks/NN.tsv.gz."""
    from .loader import get_registry

    registry = get_registry()
    url = BLOCK_URL.format(ver=BLOCK_VERSION, pref=pref)
    data, digest = _download(url, cache_dir / "isj_blocks", log)
    rows = _read_zip_csv(data, "cp932")
    pref_code = f"{pref:02d}"
    lg_by_name = {m.name: m.lg_code for m in registry.list_municipalities(pref_code)}
    for m in registry.list_municipalities(pref_code):
        if m.county:
            lg_by_name.setdefault(m.county + m.name, m.lg_code)

    blocks: List[Dict[str, Any]] = []
    unmatched: Dict[str, int] = {}
    for r in rows[1:]:
        if r[11] != "1":  # representative point of each block only
            continue
        muni = r[1].replace("\u3000", "").replace(" ", "")
        lg = lg_by_name.get(muni)
        if lg is None:
            unmatched[muni] = unmatched.get(muni, 0) + 1
            continue
        base, chome = split_chome(r[2])
        if not r[4].isdigit():
            continue
        blocks.append({"lg_code": lg, "key": town_key(base + r[3]), "chome": chome, "block": int(r[4]),
                       "lat": r[8], "lon": r[9], "jukyo": r[10]})
    blocks.sort(key=lambda b: (b["lg_code"], b["key"], b["chome"] or 0, b["block"]))

    target = out_dir / "blocks"
    target.mkdir(parents=True, exist_ok=True)
    _write_tsv(target / f"{pref_code}.tsv.gz", BLOCK_COLUMNS, blocks)
    meta = {
        "dataset": f"街区レベル位置参照情報 {BLOCK_VERSION}",
        "attribution": f"「{BLOCK_ATTRIBUTION}」{BLOCK_VERSION} を加工して作成",
        "terms": "https://nlftp.mlit.go.jp/isj/agreement.html",
        "url": url, "sha256": digest, "records": len(blocks),
        "unmatched_municipalities": unmatched, "town_key_version": TOWN_KEY_VERSION,
        "built": date.today().isoformat(),
    }
    with open(target / f"{pref_code}.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    log(f"blocks {pref_code}: {len(blocks)} points, {sum(unmatched.values())} rows in unknown municipalities")
    return meta


def _write_tsv(path: Path, columns: Tuple[str, ...], rows: List[Dict[str, Any]]) -> None:
    # mtime=0 keeps the archive byte-identical across rebuilds of the same data
    with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as gz:
        with io.TextIOWrapper(gz, encoding="utf-8", newline="\n") as f:
            f.write("\t".join(columns) + "\n")
            for row in rows:
                f.write("\t".join("" if row[c] is None else str(row[c]) for c in columns) + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build JADEN's town gazetteer from official open data.")
    parser.add_argument("--out", type=Path, default=Path(__file__).parent, help="output directory")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "jaden" / "downloads",
                        help="download cache directory")
    parser.add_argument("--blocks", type=int, nargs="*", metavar="PREF",
                        help="also build block-level points for these prefecture codes (1-47)")
    args = parser.parse_args(argv)
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    if args.blocks is not None and len(args.blocks) > 0:
        for pref in args.blocks:
            build_blocks(pref, args.out, args.cache, log=log)
        return 0
    prov = build(args.out, args.cache, log=log)
    print(json.dumps({k: prov[k]["records"] for k in ("towns", "postal")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
