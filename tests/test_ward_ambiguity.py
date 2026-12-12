"""Tests for intra-prefecture duplicate ward ambiguity resolution (Finding B-3).

Verifies:
1. Intra-prefecture ward ambiguity detection (e.g. 南区/緑区 in Kanagawa, 北区/西区 in Osaka).
2. 'Prefecture known, city ambiguous' state representation in NormalizedAddress and AddressComponents.
3. ValidationStatus.AMBIGUOUS when intra-prefecture duplicate wards are unresolvable.
4. Deterministic unique resolution when the designated city is explicitly supplied.
"""

from jaden import normalize, validate, ValidationStatus


def test_intra_pref_ambiguity_kanagawa_minami_ku():
    """神奈川県南区1-1 is ambiguous between Yokohama and Sagamihara."""
    res = normalize("神奈川県南区1-1")
    comp = res.components
    assert comp.prefecture == "神奈川県"
    assert comp.prefecture_code == "14"
    assert comp.city is None
    assert comp.ward == "南区"
    assert comp.lg_code is None
    assert comp.is_ambiguous is True
    assert len(comp.ambiguous_candidates) == 2
    assert any("横浜市南区" in c for c in comp.ambiguous_candidates)
    assert any("相模原市南区" in c for c in comp.ambiguous_candidates)
    assert res.confidence_score == 0.50

    val = validate("神奈川県南区1-1")
    assert val.status == ValidationStatus.AMBIGUOUS.value
    assert val.valid is False
    assert val.lg_code is None
    assert "Ambiguous administrative jurisdiction" in val.message


def test_intra_pref_ambiguity_kanagawa_midori_ku():
    """神奈川県緑区1-1 is ambiguous between Yokohama and Sagamihara."""
    res = normalize("神奈川県緑区1-1")
    comp = res.components
    assert comp.prefecture == "神奈川県"
    assert comp.city is None
    assert comp.ward == "緑区"
    assert comp.lg_code is None
    assert comp.is_ambiguous is True
    assert len(comp.ambiguous_candidates) == 2
    assert any("横浜市緑区" in c for c in comp.ambiguous_candidates)
    assert any("相模原市緑区" in c for c in comp.ambiguous_candidates)


def test_intra_pref_ambiguity_osaka_kita_ku():
    """Without the gazetteer, 大阪府北区梅田1-1-1 is ambiguous between Osaka City and Sakai City."""
    from jaden.engine import AddressNormalizer
    engine = AddressNormalizer(use_gazetteer=False)
    res = engine.normalize("大阪府北区梅田1-1-1")
    comp = res.components
    assert comp.prefecture == "大阪府"
    assert comp.prefecture_code == "27"
    assert comp.city is None
    assert comp.ward == "北区"
    assert comp.lg_code is None
    assert comp.is_ambiguous is True
    assert len(comp.ambiguous_candidates) == 2
    assert any("大阪市北区" in c for c in comp.ambiguous_candidates)
    assert any("堺市北区" in c for c in comp.ambiguous_candidates)
    assert res.confidence_score == 0.50

    val = engine.validate("大阪府北区梅田1-1-1")
    assert val.status == ValidationStatus.AMBIGUOUS.value
    assert val.valid is False


def test_intra_pref_ambiguity_osaka_kita_ku_resolved_by_town():
    """梅田 is registered only in 大阪市北区, so the town settles the ward; 堺市北区 has no 梅田."""
    res = normalize("大阪府北区梅田1-1-1")
    assert res.components.lg_code == "271276"
    assert res.components.city == "大阪市"
    assert res.components.municipality_inferred is True
    assert validate("大阪府北区梅田1-1-1").status == ValidationStatus.ACCEPTED.value

    # Without a town there is nothing to decide by: still ambiguous
    assert validate("大阪府北区1-1-1").status == ValidationStatus.AMBIGUOUS.value


def test_intra_pref_ambiguity_osaka_nishi_ku():
    """大阪府西区1-1 is ambiguous between Osaka City and Sakai City."""
    res = normalize("大阪府西区1-1")
    comp = res.components
    assert comp.prefecture == "大阪府"
    assert comp.city is None
    assert comp.ward == "西区"
    assert comp.lg_code is None
    assert comp.is_ambiguous is True
    assert len(comp.ambiguous_candidates) == 2
    assert any("大阪市西区" in c for c in comp.ambiguous_candidates)
    assert any("堺市西区" in c for c in comp.ambiguous_candidates)


def test_intra_pref_disambiguated_by_city_kanagawa():
    """Explicit designated city resolves Kanagawa wards deterministically."""
    yokohama = normalize("神奈川県横浜市南区1-1")
    assert yokohama.components.prefecture == "神奈川県"
    assert yokohama.components.city == "横浜市"
    assert yokohama.components.ward == "南区"
    assert yokohama.components.lg_code == "141054"
    assert yokohama.components.is_ambiguous is False
    assert yokohama.confidence_score == 1.0

    sagamihara = normalize("神奈川県相模原市南区1-1")
    assert sagamihara.components.prefecture == "神奈川県"
    assert sagamihara.components.city == "相模原市"
    assert sagamihara.components.ward == "南区"
    assert sagamihara.components.lg_code == "141534"
    assert sagamihara.components.is_ambiguous is False
    assert sagamihara.confidence_score == 1.0


def test_intra_pref_disambiguated_by_city_osaka():
    """Explicit designated city resolves Osaka wards deterministically."""
    osaka_city = normalize("大阪府大阪市北区梅田1-1")
    assert osaka_city.components.prefecture == "大阪府"
    assert osaka_city.components.city == "大阪市"
    assert osaka_city.components.ward == "北区"
    assert osaka_city.components.lg_code == "271276"
    assert osaka_city.components.is_ambiguous is False
    assert osaka_city.confidence_score == 1.0

    sakai_city = normalize("大阪府堺市北区新金岡町1-1")
    assert sakai_city.components.prefecture == "大阪府"
    assert sakai_city.components.city == "堺市"
    assert sakai_city.components.ward == "北区"
    assert sakai_city.components.lg_code == "271462"
    assert sakai_city.components.is_ambiguous is False
    assert sakai_city.confidence_score == 1.0


def test_unique_ward_in_prefecture():
    """Wards unique within their prefecture resolve directly without ambiguity."""
    res = normalize("神奈川県中区本町1-1")
    assert res.components.prefecture == "神奈川県"
    assert res.components.city == "横浜市"
    assert res.components.ward == "中区"
    assert res.components.lg_code == "141046"
    assert res.components.is_ambiguous is False


def test_tomari_mura_omitted_prefecture_ambiguity():
    """泊村1-1 is ambiguous between Furuu-gun (014036) and Kunashiri-gun (016969) in Hokkaido, and the
    town 泊村 in 四日市市 (242021)."""
    val = validate("泊村1-1")
    assert val.status == ValidationStatus.AMBIGUOUS.value
    assert val.valid is False
    assert val.is_ambiguous is True
    assert len(val.ambiguous_candidates) == 3
    assert any("014036" in c for c in val.ambiguous_candidates)
    assert any("016969" in c for c in val.ambiguous_candidates)
    assert any("242021" in c for c in val.ambiguous_candidates)


def test_tomari_mura_county_disambiguated():
    """County-specified Tomari-mura resolves uniquely and is ACCEPTED."""
    # Furuu-gun Tomari-mura
    val_furuu = validate("北海道古宇郡泊村1-1")
    assert val_furuu.status == ValidationStatus.ACCEPTED.value
    assert val_furuu.valid is True
    assert val_furuu.lg_code == "014036"

    # Kunashiri-gun Tomari-mura
    val_kunashiri = validate("北海道国後郡泊村1-1")
    assert val_kunashiri.status == ValidationStatus.ACCEPTED.value
    assert val_kunashiri.valid is True
    assert val_kunashiri.lg_code == "016969"


def test_tomari_mura_prefecture_known_ambiguity():
    """北海道泊村1-1 has known prefecture but ambiguous county/municipality jurisdiction."""
    val = validate("北海道泊村1-1")
    assert val.status == ValidationStatus.AMBIGUOUS.value
    assert val.valid is False
    assert val.is_ambiguous is True
    assert len(val.ambiguous_candidates) == 2
    assert any("014036" in c for c in val.ambiguous_candidates)
    assert any("016969" in c for c in val.ambiguous_candidates)


def test_kyoto_street_clause_end_to_end_validation():
    """Kyoto addresses resolve their ward from the registered town name when the ward is omitted."""
    # 上本能寺前町 exists only in 中京区, so the bare intersection clause still resolves to 261041
    val_bare = validate("寺町通御池上る上本能寺前町488")
    assert val_bare.status == ValidationStatus.ACCEPTED.value
    assert val_bare.lg_code == "261041"

    # Intersection clause with unambiguous ward resolves lg_code (261041) -> ACCEPTED
    val_ward = validate("中京区寺町通御池上る上本能寺前町488")
    assert val_ward.status == ValidationStatus.ACCEPTED.value
    assert val_ward.valid is True
    assert val_ward.lg_code == "261041"



def test_town_in_several_wards_of_a_city_lists_those_wards():
    """京都市骨屋町: the town is in 中京区 and 下京区, so those two are the candidates, not all 11 wards."""
    res = normalize("京都市骨屋町")
    comp = res.components
    assert comp.lg_code is None
    assert comp.is_ambiguous is True
    assert comp.ambiguous_candidates == ("京都府京都市中京区 (261041)", "京都府京都市下京区 (261068)")
    assert "town '骨屋町' is registered in 2 wards of 京都市: 中京区, 下京区" in res.notes
    assert not any("not registered" in n for n in res.notes)
    assert validate("京都市骨屋町").status == ValidationStatus.AMBIGUOUS.value

    four = normalize("京都府京都市菱屋町1")
    assert len(four.components.ambiguous_candidates) == 4
    assert any("registered in 4 wards of 京都市" in n for n in four.notes)


def test_town_in_no_ward_of_a_city_still_says_so():
    """A town registered in no ward keeps the old note and every ward as a candidate."""
    res = normalize("京都市存在しない町")
    assert res.components.lg_code is None
    assert len(res.components.ambiguous_candidates) == 11
    assert "town '存在しない町' is not registered in any ward of 京都市" in res.notes
