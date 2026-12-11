"""Readings of single kanji, learnt from Japan Post's names and their kana.

Mail drops a long vowel (東京 トウキョウ TOKYO), but two vowels of two words are two sounds: 豊岡 is トヨ + オカ,
TOYOOKA, and 山内 ヤマノウチ is YAMANOUCHI. A name written in kanji does not show where its words begin, so the
gazetteer build learns which sounds each kanji is read with from the names Japan Post reads, and keeps two
vowels apart only where every way of reading the name with those readings puts a word break between them.

Learning is expectation maximisation over the ways each name's kanji can share out its kana: each kanji takes
one to six sounds, the first a sound of its own (not ッ, ン or ー), and a particle (ノ, ガ, ツ) may join two
kanji without being written. The expected uses of every reading come out of it, and with them how each reading
sits next to a vowel:

- a reading beginning ウ or オ "stands" when it is mostly found where nothing could merge with it (浦 ウラ in
  浦和, 福浦), not only after an O or U it could be the length of (生 ウ in 麻生 アソウ, 蒲生 ガモウ);
- a reading ending O or U is "free" when it is found before other sounds too (豊 トヨ in 豊田, 豊岡), not only
  before the vowel it would merge with.

A break between two kanji at a vowel that would fold is taken only when the reading after it stands and the
reading before it is free, in every reading of the name. Where unsure, nothing is taken and the vowels fold as
before. A reading counts for a kanji only when other names show it, names that do not share the kanji's
neighbours: a word's own spelling does not prove itself.
"""

from collections import defaultdict
from typing import Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from .kana import _LONGEST_READING, _is_kana, _kana_units, _name_tokens, _read_as

Reading = Tuple[str, str]                       # (kanji, kana)
Arc = Tuple[int, int, int, bool]                # (first sound, end, reading id or -1, a particle follows it)

_PARTICLES = ("ノ", "ガ", "ツ")                # may join two kanji unwritten: 山内 ヤマ(ノ)ウチ
_TAKEN_PARTICLES = ("ノ", "ツ")                # may be read into a kanji's reading: 内 ノウチ, 山 ヤマノ
_LEARNT_LONGEST = 6                             # sounds one kanji is read with while learning
_ITERATIONS = 10
_ATTESTED = 1.0                                 # expected uses in other names that make a reading the kanji's
_ALONE = 4.0                                    # uses that show where a reading stands
_SHARE = 0.25                                   # ... and their share of the uses that show nothing
_UNSEEN = 1e-12                                 # posteriors below this are rounding, not evidence


def _merges(letters: List[str], j: int) -> bool:
    """The sound at j is a vowel that would fold into the sound before it (OU, OO, UU)."""
    if not 0 < j < len(letters):
        return False
    here, before = letters[j], letters[j - 1][-1:]
    return (here == "U" and before in ("O", "U")) or (here == "O" and before == "O")


def _kanji_pairs(tokens: List[Tuple[str, str]]) -> List[str]:
    return sorted({tokens[i][1] + tokens[i + 1][1] for i in range(len(tokens) - 1)
                   if tokens[i][0] == tokens[i + 1][0] == "kanji"})


def _arcs(tokens: List[Tuple[str, str]], sounds: List[str]) -> Optional[List[List[Tuple[int, int, str, bool]]]]:
    """Every way each token of a name can be read, as (first sound, end, kana of a kanji's reading, a particle
    follows it), keeping only those on some reading of the whole name. None when no reading fits."""
    n, m = len(tokens), len(sounds)
    kana = [_is_kana(s) for s in sounds]
    starts = [kana[j] and sounds[j][0] not in "ッンー" for j in range(m)]
    raw: List[List[Tuple[int, int, str, bool]]] = []
    for i, (kind, ch) in enumerate(tokens):
        row: List[Tuple[int, int, str, bool]] = []
        if kind == "kanji":
            joined = i + 1 < n and tokens[i + 1][0] == "kanji"
            for j in range(m):
                k = j
                while starts[j] and k < m and k - j < _LEARNT_LONGEST and kana[k]:
                    k += 1
                    reading = "".join(sounds[j:k])
                    row.append((j, k, reading, False))
                    if joined and k < m and sounds[k] in _PARTICLES:
                        row.append((j, k + 1, reading, True))
        else:
            row = [(j, j + 1, "", False) for j in range(m) if _read_as(ch, sounds[j])]
        raw.append(row)
    ahead: List[Set[int]] = [set() for _ in range(n + 1)]
    ahead[0].add(0)
    for i in range(n):
        ahead[i + 1].update(k for j, k, _, _ in raw[i] if j in ahead[i])
    if m not in ahead[n]:
        return None
    behind: List[Set[int]] = [set() for _ in range(n + 1)]
    behind[n].add(m)
    for i in range(n - 1, -1, -1):
        behind[i].update(j for j, k, _, _ in raw[i] if k in behind[i + 1])
    return [[a for a in raw[i] if a[0] in ahead[i] and a[1] in behind[i + 1]] for i in range(n)]


class KanjiReadings:
    """Readings of single kanji and where they stand, learnt with learn(); word_starts() reads a name with them."""

    def __init__(self) -> None:
        self.names = 0
        self._counts: Dict[str, Dict[str, float]] = {}          # kanji -> reading -> expected uses
        self._alone: Dict[Reading, Tuple[float, float]] = {}     # (where nothing merges, after a vowel it could lengthen)
        self._open: Dict[Reading, Tuple[float, float]] = {}      # (before other sounds, before a vowel it would merge with)
        self._index: Dict[Tuple[str, str], int] = {}             # (name, kana) -> its uses below
        self._uses: List[Dict[str, Dict[str, float]]] = []       # per name: kanji -> reading -> expected uses
        self._postings: Dict[str, List[int]] = {}                # two kanji side by side -> the names with them
        self._posting_sets: Dict[str, Set[int]] = {}
        self._pair_uses: Dict[Tuple[str, str], Dict[str, float]] = {}   # (two kanji, one of them) -> reading -> uses
        self._lexicons: Dict[Tuple[str, Optional[str], Optional[str], int], Set[str]] = {}
        self._starts: Dict[Tuple[str, str], Optional[Set[int]]] = {}

    # ------------------------------------------------------------------ learning
    @classmethod
    def learn(cls, pairs: Iterable[Tuple[str, str]], iterations: int = _ITERATIONS) -> "KanjiReadings":
        """Learns from (name, kana) pairs. The same pairs give the same readings, in any order."""
        ids: Dict[Reading, int] = {}
        keys: List[Reading] = []
        names: List[Tuple[str, str, List[str], List[List[Arc]], List[float]]] = []
        seen: Set[Tuple[str, str]] = set()
        for name, kana in sorted(set(pairs)):
            tokens = _name_tokens(name)
            if not any(kind == "kanji" for kind, _ in tokens):
                continue
            units = _kana_units(kana)
            sounds = [s for s, _ in units]
            if (name, "".join(sounds)) in seen:
                continue                # the same kana written another way
            seen.add((name, "".join(sounds)))
            found = _arcs(tokens, sounds)
            if found is None:
                continue
            coded: List[List[Arc]] = []
            for (kind, ch), options in zip(tokens, found):
                out: List[Arc] = []
                for j, k, reading, particle in options:
                    key = -1
                    if kind == "kanji":
                        key = ids.setdefault((ch, reading), len(keys))
                        if key == len(keys):
                            keys.append((ch, reading))
                    out.append((j, k, key, particle))
                coded.append(out)
            # a non-particle arc of a kanji followed by a kanji carries (1 - q), a particle arc q
            joined = [1.0 if i + 1 < len(tokens) and tokens[i + 1][0] == "kanji" and kind == "kanji" else 0.0
                      for i, (kind, _) in enumerate(tokens)]
            names.append((name, "".join(sounds), [letters for _, letters in units], coded, joined))

        kanji_of = [k for k, _ in keys]
        theta = [1.0] * len(keys)
        q = 0.1
        model = cls()
        iterations = max(1, iterations)
        for step in range(iterations):
            last = step == iterations - 1
            counts = [0.0] * len(keys)
            particles = 0.0
            joins = 0
            alone: Dict[int, List[float]] = defaultdict(lambda: [0.0, 0.0])
            open_: Dict[int, List[float]] = defaultdict(lambda: [0.0, 0.0])
            for name, sounds_key, letters, arcs, joined in names:
                n, m = len(arcs), len(letters)
                weights = [[(theta[key] * (q if particle else 1.0 - q * joined[i]) if key >= 0 else 1.0)
                            for _, _, key, particle in row] for i, row in enumerate(arcs)]
                alpha = [[0.0] * (m + 1) for _ in range(n + 1)]
                alpha[0][0] = 1.0
                for i, row in enumerate(arcs):
                    a_i, a_next = alpha[i], alpha[i + 1]
                    for (j, k, _, _), w in zip(row, weights[i]):
                        if a_i[j]:
                            a_next[k] += a_i[j] * w
                total = alpha[n][m]
                if total <= 0.0:
                    continue
                beta = [[0.0] * (m + 1) for _ in range(n + 1)]
                beta[n][m] = 1.0
                for i in range(n - 1, -1, -1):
                    b_i, b_next = beta[i], beta[i + 1]
                    for (j, k, _, _), w in zip(arcs[i], weights[i]):
                        b_i[j] += w * b_next[k]
                joins += int(sum(joined))
                mine: Dict[int, float] = {}
                for i, row in enumerate(arcs):
                    a_i, b_next = alpha[i], beta[i + 1]
                    for (j, k, key, particle), w in zip(row, weights[i]):
                        if key < 0:
                            continue
                        p = a_i[j] * w * b_next[k] / total
                        if p <= _UNSEEN:
                            continue
                        mine[key] = mine.get(key, 0.0) + p
                        if particle:
                            particles += p
                        if last:
                            end = k - 1 if particle else k
                            first, final = letters[j], letters[end - 1][-1:]
                            if first in ("U", "O"):
                                alone[key][1 if _merges(letters, j) else 0] += p
                            if final in ("O", "U"):
                                open_[key][1 if end < m and _merges(letters, end) else 0] += p
                for key, p in mine.items():
                    counts[key] += p
                if last:
                    uses: Dict[str, Dict[str, float]] = {}
                    for key, p in mine.items():
                        ch, reading = keys[key]
                        uses.setdefault(ch, {})[reading] = p
                    model._index[(name, sounds_key)] = len(model._uses)
                    model._uses.append(uses)
            if not last:
                totals: Dict[str, float] = defaultdict(float)
                for key, c in enumerate(counts):
                    totals[kanji_of[key]] += c
                theta = [c / totals[kanji_of[key]] if totals[kanji_of[key]] else 0.0 for key, c in enumerate(counts)]
                q = particles / max(joins, 1)

        for key, c in enumerate(counts):
            if c > _UNSEEN:
                ch, reading = keys[key]
                model._counts.setdefault(ch, {})[reading] = c
        model._alone = {keys[key]: (v[0], v[1]) for key, v in sorted(alone.items())}
        model._open = {keys[key]: (v[0], v[1]) for key, v in sorted(open_.items())}
        model.names = len(model._uses)
        for (name, _), idx in sorted(model._index.items(), key=lambda kv: kv[1]):
            for pair in _kanji_pairs(_name_tokens(name)):
                model._postings.setdefault(pair, []).append(idx)
                for ch in sorted(set(pair)):
                    sums = model._pair_uses.setdefault((pair, ch), {})
                    for reading, p in model._uses[idx].get(ch, {}).items():
                        sums[reading] = sums.get(reading, 0.0) + p
        model._posting_sets = {pair: set(idxs) for pair, idxs in model._postings.items()}
        return model

    @property
    def readings(self) -> int:
        """How many readings of single kanji the names show (at least one expected use)."""
        return sum(1 for rs in self._counts.values() for c in rs.values() if c >= _ATTESTED)

    # ------------------------------------------------------------------ reading a name
    def _stands(self, reading: Reading) -> bool:
        alone, merged = self._alone.get(reading, (0.0, 0.0))
        return alone >= max(_ALONE, _SHARE * merged)

    def _free(self, reading: Reading) -> bool:
        apart, merged = self._open.get(reading, (0.0, 0.0))
        return apart >= max(_ALONE, _SHARE * merged)

    def _lexicon(self, tokens: List[Tuple[str, str]], i: int, own: int) -> Set[str]:
        """The readings other names show for the kanji at i: those that share neither of its neighbours
        (nor are this name)."""
        ch = tokens[i][1]
        left = tokens[i - 1][1] + ch if i and tokens[i - 1][0] == "kanji" else None
        right = ch + tokens[i + 1][1] if i + 1 < len(tokens) and tokens[i + 1][0] == "kanji" else None
        memo = (ch, left, right, -1 if left or right else own)
        found = self._lexicons.get(memo)
        if found is not None:
            return found
        left_out: Dict[str, float] = defaultdict(float)
        pairs = sorted({p for p in (left, right) if p})
        for pair in pairs:
            for reading, p in self._pair_uses.get((pair, ch), {}).items():
                left_out[reading] += p
        if len(pairs) == 2:
            # a name with both neighbours was counted twice
            few, many = sorted(pairs, key=lambda p: (len(self._postings.get(p, [])), p))
            both = self._posting_sets.get(many, set())
            for idx in self._postings.get(few, []):
                if idx in both:
                    for reading, p in self._uses[idx].get(ch, {}).items():
                        left_out[reading] -= p
        elif not pairs and own >= 0:
            for reading, p in self._uses[own].get(ch, {}).items():
                left_out[reading] += p
        found = {r for r, c in self._counts.get(ch, {}).items() if c - left_out.get(r, 0.0) >= _ATTESTED}
        self._lexicons[memo] = found
        return found

    def word_starts(self, name: str, units: List[Tuple[str, str]]) -> Optional[Set[int]]:
        """The sounds of a reading that begin a word of the name in every reading of it, kanji next to kanji
        included, or None when the readings give nothing to go by: no two kanji side by side, no vowel that could
        fold, or no reading of the name made of readings its kanji have."""
        sounds = [s for s, _ in units]
        memo = (name, "".join(sounds))
        if memo in self._starts:
            return self._starts[memo]
        found = self._word_starts(name, sounds, [letters for _, letters in units])
        self._starts[memo] = found
        return found

    def _word_starts(self, name: str, sounds: List[str], letters: List[str]) -> Optional[Set[int]]:
        tokens = _name_tokens(name)
        n, m = len(tokens), len(sounds)
        if not _kanji_pairs(tokens) or not any(_merges(letters, j) for j in range(1, m)):
            return None
        kana = [_is_kana(s) for s in sounds]
        starts = [kana[j] and sounds[j][0] not in "ッンー" for j in range(m)]
        own = self._index.get((name, "".join(sounds)), -1)
        lexicons = [self._lexicon(tokens, i, own) if kind == "kanji" else set() for i, (kind, _) in enumerate(tokens)]

        # (sound, what came before: (kanji, reading), ("", particle) or None) -> the breaks every way here takes
        layer: Dict[Tuple[int, Optional[Reading]], FrozenSet[int]] = {(0, None): frozenset()}
        for i, (kind, ch) in enumerate(tokens):
            ahead: Dict[Tuple[int, Optional[Reading]], FrozenSet[int]] = {}

            def reach(state: Tuple[int, Optional[Reading]], breaks: FrozenSet[int]) -> None:
                seen = ahead.get(state)
                ahead[state] = breaks if seen is None else seen & breaks

            for (j, before), breaks in layer.items():
                if kind != "kanji":
                    if j < m and _read_as(ch, sounds[j]):
                        same = tokens[i - 1][0] == kind and kind in ("kana", "sign") if i else True
                        reach((j + 1, None), breaks if same else breaks | {j})
                    continue
                allowed = lexicons[i]
                k = j
                while j < m and starts[j] and k < m and k - j < _LONGEST_READING and kana[k]:
                    k += 1
                    reading = "".join(sounds[j:k])
                    if allowed and reading not in allowed:
                        continue
                    taken: Set[int] = set()
                    if i and not (before and _merges(letters, j) and not self._parts_at(before, (ch, reading), sounds, j, k)):
                        taken.add(j)
                    after: Optional[Reading] = (ch, reading)
                    if allowed and k - j >= 2:
                        rest = "".join(sounds[j + 1:k])
                        if (sounds[j] in _TAKEN_PARTICLES and rest in allowed and (j == 0 or sounds[j - 1] != "ン")
                                and (not _merges(letters, j + 1) or self._stands((ch, rest)))):
                            taken.add(j + 1)            # 内 ノ|ウチ: the particle read into the kanji is a word
                        if sounds[k - 1] in _TAKEN_PARTICLES and "".join(sounds[j:k - 1]) in allowed:
                            taken.add(k - 1)            # 山 ヤマ|ノ
                            after = ("", sounds[k - 1])
                    reach((k, after), breaks | taken)
                    if i + 1 < n and tokens[i + 1][0] == "kanji" and k < m and sounds[k] in _PARTICLES:
                        reach((k + 1, ("", sounds[k])), breaks | taken | {k})
            layer = ahead
        ends = [breaks for (j, _), breaks in layer.items() if j == m]
        if not ends:
            return None
        common = frozenset.intersection(*ends)
        return {b for b in common if 0 < b < m and sounds[b] != "ー"}

    def _parts_at(self, before: Reading, reading: Reading, sounds: List[str], j: int, k: int) -> bool:
        """Whether a vowel that would fold, at the start of `reading`, begins a word after `before` (a kanji's
        reading, or ("", particle))."""
        if not self._stands(reading):
            return False
        if not before[0]:
            return True
        if not self._free(before):
            return False
        # 大音 オオト: 大 オ + 音 オト, or 大 オオ + 音 (オ)ト with the vowel said once; when the longer reading is
        # the usual one, the vowel may be its length
        if k - j >= 2:
            uses = self._counts.get(before[0], {})
            longer = uses.get(before[1] + sounds[j], 0.0)
            if longer >= max(_ATTESTED, uses.get(before[1], 0.0)):
                return False
        return True
