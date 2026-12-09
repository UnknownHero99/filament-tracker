from __future__ import annotations

import re
import unicodedata


def norm_uid(value: str | None) -> str | None:
    """Normalise a tag UID to upper-case hex. Returns None for empty / all-zero UIDs.

    The AMS reports `tag_uid` as 16 hex chars; for the 4-byte UIDs of MIFARE Classic
    tags the second half is zero padding, which is stripped here.
    """
    if not value:
        return None
    h = re.sub(r"[^0-9a-fA-F]", "", str(value)).upper()
    if not h or set(h) == {"0"}:
        return None
    if len(h) == 16 and h.endswith("00000000"):
        h = h[:8]
    return h


def uid_variants(uid: str | None) -> set[str]:
    """The UID plus its byte-reversed form (readers disagree on byte order)."""
    u = norm_uid(uid)
    if not u:
        return set()
    rev = "".join(reversed([u[i : i + 2] for i in range(0, len(u), 2)]))
    return {u, rev}


def norm_hex_color(value: str | None) -> str | None:
    if not value:
        return None
    h = re.sub(r"[^0-9a-fA-F]", "", str(value)).upper()
    if len(h) >= 6:
        return h[:6]
    return None


def color_distance(a: str | None, b: str | None) -> float:
    a, b = norm_hex_color(a), norm_hex_color(b)
    if not a or not b:
        return 999.0
    ra, ga, ba = (int(a[i : i + 2], 16) for i in (0, 2, 4))
    rb, gb, bb = (int(b[i : i + 2], 16) for i in (0, 2, 4))
    return ((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5


# Rough densities (g/cm3) used when auto-creating filaments in Spoolman.
DENSITY = {
    "PLA": 1.24,
    "PETG": 1.27,
    "PET": 1.27,
    "ABS": 1.04,
    "ASA": 1.07,
    "TPU": 1.21,
    "PA": 1.14,
    "PAHT": 1.14,
    "PC": 1.20,
    "PVA": 1.23,
    "HIPS": 1.04,
    "PP": 0.90,
}


def density_for(material: str | None) -> float:
    if not material:
        return 1.24
    m = material.upper().split("-")[0].split(" ")[0]
    return DENSITY.get(m, 1.24)


# Fuzzy search ----------------------------------------------------------------
_WORD = re.compile(r"[a-z0-9+]+")


def fold(text: str) -> str:
    """Lower-case without accents, so "trcek" finds "Trček"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def search_words(text: str) -> list[str]:
    return _WORD.findall(fold(text))


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Edit distance where swapping two neighbouring letters counts as one edit ("blakc" -> "black").
    Gives up (returns limit + 1) once it can't be within `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            d = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                d = min(d, before[j - 2] + 1)
            cur.append(d)
        if min(cur) > limit:
            return limit + 1
        before, prev = prev, cur
    return prev[-1]


def _word_score(token: str, word: str) -> int:
    """3 = word starts with the token, 2 = contains it, 1 = close enough (a typo), 0 = no match."""
    if word.startswith(token):
        return 3
    if len(token) >= 3 and token in word:
        return 2
    if len(token) < 4:
        return 0
    limit = 1 if len(token) < 7 else 2
    if _edit_distance(token, word, limit) <= limit:
        return 1
    # a typo in what's typed so far: "mat" ... "matet" vs "matte"
    if len(word) > len(token) and _edit_distance(token, word[: len(token)], 1) <= 1:
        return 1
    return 0


class FuzzyQuery:
    """Matches every word of a query against texts, tolerating typos ("mate blak" finds "Matte Black").

    Word scores are cached, so scoring thousands of texts that share a vocabulary stays fast.
    """

    def __init__(self, q: str):
        self.raw = [t for t in fold(q).split() if t]
        self.tokens = [search_words(t) for t in self.raw]
        self._cache: list[dict[str, int]] = [{} for _ in self.raw]

    def __bool__(self) -> bool:
        return bool(self.raw)

    def score(self, text: str) -> int | None:
        """Sum of the best word score per query word; None if some query word doesn't match at all."""
        low = fold(text)
        words = None
        total = 0
        for i, raw in enumerate(self.raw):
            if raw in low:  # plain substring, also across words and punctuation ("pla+", "ral 7016")
                total += 3
                continue
            if words is None:
                words = set(search_words(low))
            cache = self._cache[i]
            best = 0
            for part in self.tokens[i] or [raw]:
                part_best = 0
                for w in words:
                    s = cache.get(f"{part}\0{w}")
                    if s is None:
                        s = cache[f"{part}\0{w}"] = _word_score(part, w)
                    if s > part_best:
                        part_best = s
                        if s == 3:
                            break
                if not part_best:
                    return None
                best += part_best
            total += best / max(1, len(self.tokens[i]))
        return total
