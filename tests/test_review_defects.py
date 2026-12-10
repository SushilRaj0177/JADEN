"""Defects found by independent reviews of v0.3 (18 Nov 2026), each pinned by the input that showed it."""

import time

import pytest

import jaden
from jaden.engine import MAX_INPUT_CHARS


@pytest.mark.parametrize("text", ["9" * 20000, "一" * 5000, "東京都港区芝公園" + "4" * 4400])
def test_overlong_input_is_rejected_quickly_without_crashing(text: str) -> None:
    start = time.perf_counter()
    v = jaden.validate(text)
    res = jaden.normalize(text)
    assert time.perf_counter() - start < 1.0
    assert v.status == "MALFORMED" and "at most" in v.message
    assert res.canonical == "" and res.confidence_score == 0.0
    assert jaden.match_key(text) is None


def test_input_at_the_limit_is_still_read() -> None:
    address = "東京都港区芝公園4-2-8"
    padded = address + " " * (MAX_INPUT_CHARS - len(address))
    assert jaden.validate(padded).status == "ACCEPTED"


@pytest.mark.parametrize("address", [
    "徳島県板野郡松茂町中喜来字前原西一番越14",       # a town name holding 一番: 14番地 is still the lot
    "東京都港区芝公園4-2-8",
    "東京都港区麻布十番1-2-3",
])
def test_canonical_form_is_stable(address: str) -> None:
    once = jaden.normalize(address).canonical
    assert jaden.normalize(once).canonical == once


def test_number_after_a_name_with_ichiban_is_the_lot() -> None:
    c = jaden.normalize("徳島県板野郡松茂町中喜来字前原西一番越14番地").components
    assert c.banchi == 14 and c.building is None


@pytest.mark.parametrize("address", ["東京都千代田区丸の内0-0-0", "東京都千代田区丸の内1-0-1", "東京都港区芝公園4丁目2番0号"])
def test_zero_block_numbers_are_rejected(address: str) -> None:
    v = jaden.validate(address)
    assert v.status == "MALFORMED" and "numbered 0" in v.message


@pytest.mark.parametrize("text", ["東京都23区", "東京府東京市麹町区永田町1丁目"])
def test_unresolved_text_is_returned_as_written(text: str) -> None:
    res = jaden.normalize(text)
    assert res.canonical == text
    assert any("not interpreted" in n for n in res.notes)


@pytest.mark.parametrize("text, unit", [
    ("東京都港区芝公園4-2-8に送って下さい", None),
    ("東京都港区芝公園4-2-8 ハイツ田中101号室までお願いします", "101号室"),
    ("東京都港区芝公園4-2-8 芝ビル3階 宛", None),
])
def test_a_sentence_after_the_address_is_not_a_building(text: str, unit: object) -> None:
    c = jaden.normalize(text).components
    assert c.building in (None, "ハイツ田中", "芝ビル")
    assert c.unit == unit
    assert jaden.validate(text).status == "ACCEPTED"


def test_building_names_with_hiragana_are_kept() -> None:
    assert jaden.normalize("東京都港区芝公園4-2-8 グランデ芝101").components.building == "グランデ芝"


def test_unregistered_town_says_only_the_municipality_was_verified() -> None:
    v = jaden.validate("東京都港区ほげほげ4-2-8")
    assert v.verification_level == "municipality"
    assert any("not registered" in w for w in v.warnings)
    assert jaden.validate("東京都港区ほげほげ4-2-8", strict=True).status != "ACCEPTED"


@pytest.mark.parametrize("address", ["三重県四日市市采女町100", "三重県四日市市釆女町100"])
def test_both_spellings_of_uneme_are_the_registered_town(address: str) -> None:
    v = jaden.validate(address)
    assert v.status == "ACCEPTED" and v.verification_level == "town"


@pytest.mark.parametrize("text, status, city", [
    ("鹿島市1-1", "AMBIGUOUS", None),             # Saga's 鹿島市, or Ibaraki's 鹿嶋市 written the usual way
    ("鹿嶋市1-1", "ACCEPTED", "鹿嶋市"),          # the variant spelling is only Ibaraki's
    ("鹿島市大字高津原1", "ACCEPTED", "鹿島市"),  # the town decides
    ("鹿島市平井1", "ACCEPTED", "鹿嶋市"),
    ("茨城県鹿島市平井1", "ACCEPTED", "鹿嶋市"),  # the prefecture decides
])
def test_kashima_needs_the_prefecture_or_the_town(text: str, status: str, city: object) -> None:
    v = jaden.validate(text)
    assert v.status == status
    if city:
        assert jaden.normalize(text).components.city == city


@pytest.mark.parametrize("text", ["栄町2-11-27 2階", "東川町7-9 オフィス1階"])
def test_a_building_after_the_numbers_keeps_the_town_reading_open(text: str) -> None:
    """Found by the held-out test: a floor or building after the numbers switched the check off."""
    assert jaden.validate(text).status == "AMBIGUOUS"


def test_municipalities_sharing_a_name_also_bring_the_towns_of_that_name() -> None:
    """'池田町5-28' is one of four municipalities, or a town 池田町 inside another city (五島市, 西宮市...)."""
    v = jaden.validate("池田町5-28")
    assert v.status == "AMBIGUOUS"
    assert any("422118" in c for c in v.ambiguous_candidates)   # 長崎県五島市
    assert any("282049" in c for c in v.ambiguous_candidates)   # 兵庫県西宮市
    assert len(v.ambiguous_candidates) > 4


# Found by the demo's phone-user bot (Dec 2026): a stray character after a registered town was folded into the town
# and the town reported as verified ('芝公園園', romaji 'Shibakoen 園')
@pytest.mark.parametrize("text, town", [
    ("東京都港区芝公園園4-2-8", "芝公園"),          # a doubled last character, before a 丁目
    ("東京都港区芝公園公4-2-8", "芝公園"),          # one stray character
    ("東京都千代田区丸の内内1-9-1", "丸の内"),
])
def test_stray_text_after_a_town_is_not_verified(text: str, town: str) -> None:
    res = jaden.normalize(text)
    assert res.components.town_verified is False
    assert any(town in s for s in res.suggestions)
    fixed = jaden.normalize(text, autocorrect=True)
    assert fixed.components.town_verified is True and fixed.components.town == town
    assert jaden.validate(text).reason != "VERIFIED_CHOME"


def test_an_unmarked_aza_after_a_town_is_still_verified() -> None:
    # '吉良町中野' + '郷中': a 字 written without 字 below a registered 大字 is part of a real address
    assert jaden.normalize("愛知県西尾市吉良町中野郷中10").components.town_verified is True


# Found by fuzzing one-character changes of real towns (Dec 2026): 丁 and the other lot-series letters lead a lot
# number, but before a 丁目 of a town divided into 丁目 they are stray characters, not part of the town
@pytest.mark.parametrize("text, suggestion", [
    ("東京都港区芝公園丁四丁目二番八号", "東京都港区芝公園4丁目2番8号"),
    ("埼玉県さいたま市浦和区高砂丁3-15-1", "埼玉県さいたま市浦和区高砂3丁目15番1号"),
])
def test_a_lot_series_letter_before_a_chome_is_stray(text: str, suggestion: str) -> None:
    res = jaden.normalize(text)
    assert res.components.town_verified is False
    assert suggestion in res.suggestions


def test_a_lot_series_letter_before_a_lot_still_reads() -> None:
    res = jaden.normalize("高知県香美市土佐山田町甲394")
    assert res.components.town_verified is True and res.canonical == "高知県香美市土佐山田町甲394番"


# Found by fuzzing (Dec 2026): block numbers typed with spaces, with a space after the town too
@pytest.mark.parametrize("text, canonical", [
    ("東京都 港区 芝公園 4 2 8", "東京都港区芝公園4丁目2番8号"),
    ("東京都港区芝公園　４　２　８", "東京都港区芝公園4丁目2番8号"),
    ("東京都港区芝公園 4 2 8 302", "東京都港区芝公園4丁目2番8号 302"),
    ("東京都港区芝公園4 2 8 302", "東京都港区芝公園4丁目2番8号 302"),
    ("東京都江東区潮見188 703", "東京都江東区潮見188番 703号室"),      # a number and a room stay that
])
def test_spaced_block_numbers(text: str, canonical: str) -> None:
    assert jaden.normalize(text).canonical == canonical


# Found by fuzzing (Dec 2026): a lot in a town divided into 丁目 put Japanese into the English line ('4番地2 Shibakoen')
def test_a_lot_in_a_chome_town_reads_in_english_and_back() -> None:
    res = jaden.normalize("東京都港区芝公園4番地2")
    assert res.romaji == "4-banchi-2 Shibakoen, Minato-ku, Tokyo 105-0011"
    assert jaden.normalize(res.romaji).canonical == res.canonical == "東京都港区芝公園4番地の2"


# Found by the Japan-wide fuzz (Dec 2026): a registered town whose name holds a number written in kanji, as the
# registry writes it, was cut at the number ('西十一線北三十号1' read as 西１１線北 30番 1号室)
@pytest.mark.parametrize("text, canonical", [
    ("北海道空知郡上富良野町西十一線北三十号1", "北海道空知郡上富良野町西十一線北三十号1番"),
    ("北海道空知郡上富良野町西十一線北三十号", "北海道空知郡上富良野町西十一線北三十号"),
    ("北海道空知郡上富良野町西11線北30号1", "北海道空知郡上富良野町西十一線北三十号1番"),     # digits, as before
])
def test_a_town_numbered_in_kanji_is_read_whole(text: str, canonical: str) -> None:
    res = jaden.normalize(text)
    assert res.canonical == canonical and res.components.town_verified is True


@pytest.mark.parametrize("text, town", [
    ("愛知県岡崎市上六名町木ノ座20番地", "上六名町木ノ座"),        # a numeral inside a word is not a number of the name
    ("青森県平川市八幡崎宮本88番地", "八幡崎宮本"),
    ("東京都港区六本木一丁目2-3", "六本木"),
])
def test_a_numeral_inside_a_word_stays_part_of_the_name(text: str, town: str) -> None:
    assert jaden.normalize(text).components.town == town


# Found by the Japan-wide fuzz (Dec 2026): towns whose registered name starts with, or holds, its number were read as
# block numbers with no town ('六丁目1' in 下田市 is the town 六丁目, not 6丁目 of nothing)
@pytest.mark.parametrize("text, town", [
    ("静岡県下田市六丁目1", "六丁目"),
    ("北海道上川郡東川町一号北1", "一号北"),
    ("北海道上川郡東神楽町二十一号1", "二十一号"),
    ("愛知県半田市十一号地1", "十一号地"),
    ("愛知県知多郡武豊町字五号地1", "字五号地"),
    ("宮城県加美郡加美町字百目木三番1", "字百目木三番"),
    ("宮城県加美郡加美町字新諸畑一番1", "字新諸畑一番"),
    ("宮城県遠田郡涌谷町字源右エ門沖名二号1", "字源右エ門沖名二号"),
])
def test_a_town_named_by_its_number_is_read(text: str, town: str) -> None:
    res = jaden.normalize(text)
    assert res.components.town == town and res.components.town_verified is True


def test_an_address_with_no_town_still_has_none() -> None:
    assert jaden.normalize("東京都港区4丁目2-8").components.town is None


# Found by the Japan-wide fuzz (Dec 2026): a stray character read as a 字 below a town, although a registered town is
# one character away; and a stray 丁 before a written 丁目 in a town whose 丁目 come from Japan Post
@pytest.mark.parametrize("text, suggestion", [
    ("京都府京都市下京区天神町前町1", "京都府京都市下京区天神前町1番"),
    ("京都府京都市上京区上立売町東町1", "京都府京都市上京区上立売東町1番"),
    ("北海道札幌市白石区平和通丁十七丁目北1", "北海道札幌市白石区平和通十七丁目北1番"),
])
def test_a_near_registered_town_beats_a_loose_reading(text: str, suggestion: str) -> None:
    res = jaden.normalize(text)
    assert res.components.town_verified is False and suggestion in res.suggestions
