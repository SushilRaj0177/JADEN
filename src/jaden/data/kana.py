"""Kana as Japan Post spells it, and the characters of a name as they are read.

Shared by the gazetteer build (build_gazetteer) and the kanji readings it learns (kanji_readings).
"""

import unicodedata
from typing import Dict, List, Tuple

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
