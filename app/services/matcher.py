from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import pykakasi
from pypinyin import Style, lazy_pinyin
from unidecode import unidecode

from app.services.apple_music import AppleMusicClient, AppleTrack
from app.services.netease import NetEaseTrack

logger = logging.getLogger(__name__)

_KAKASI = pykakasi.kakasi()

# Version tags adapted from GodDancing/TransLyric-Enhanced (TLTrackIdentityResolver.m & TLTranslator.m)
VERSION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("live", re.compile(r"\blive\b|现场|現場|ライヴ|ライブ", re.IGNORECASE)),
    ("instrumental", re.compile(r"instrumental|伴奏|纯音乐|純音楽|off\s*vocal|インスト", re.IGNORECASE)),
    ("remix", re.compile(r"\bremix\b|リミックス", re.IGNORECASE)),
    ("acoustic", re.compile(r"\bacoustic\b|アコースティック", re.IGNORECASE)),
    ("karaoke", re.compile(r"\bkaraoke\b|カラオケ", re.IGNORECASE)),
    ("dj", re.compile(r"\bdj\b|dj(?:[\u4e00-\u9fff]|版|舞曲|remix)", re.IGNORECASE)),
    ("cover", re.compile(r"\bcover\b|翻唱|カヴァー|歌ってみた", re.IGNORECASE)),
    (
        "speed",
        re.compile(
            r"(?:^|[\s(\[（【_-])\d(?:\.\d+)?x(?:$|[\s)\]）】_-]|版|氛围)|"
            r"sped\s*up|speed\s*up|slowed|nightcore|加速|降速|降调|升调|变速|写作业版",
            re.IGNORECASE,
        ),
    ),
]

# Well-known cross-platform artist aliases where NetEase & Apple Music use different official names/abbreviations
ARTIST_ALIASES: Dict[str, List[str]] = {
    "ずっと真夜中でいいのに": ["ZUTOMAYO"],
    "結束バンド": ["kessoku band"],
    "ヨルシカ": ["Yorushika"],
    "當山みれい": ["MIREI", "Mirei Touyama"],
    "当山みれい": ["MIREI", "Mirei Touyama"],
    "米津玄師": ["Kenshi Yonezu", "米津玄师"],
    "米津玄师": ["Kenshi Yonezu", "米津玄師"],
    "坂本龍一": ["Ryuichi Sakamoto", "坂本龙一"],
    "坂本龙一": ["Ryuichi Sakamoto", "坂本龍一"],
    "澤野弘之": ["Hiroyuki Sawano", "泽野弘之"],
    "泽野弘之": ["Hiroyuki Sawano", "澤野弘之"],
    "久石譲": ["Joe Hisaishi", "久石让"],
    "久石让": ["Joe Hisaishi", "久石譲"],
    "宇多田ヒカル": ["Hikaru Utada"],
    "椎名林檎": ["Sheena Ringo"],
    "藤井風": ["Fujii Kaze", "藤井风"],
    "藤井风": ["Fujii Kaze", "藤井風"],
    "桜高軽音部": ["Ho-kago Tea Time"],
    "放課後ティータイム": ["Ho-kago Tea Time"],
    "周杰伦": ["Jay Chou"],
    "周杰倫": ["Jay Chou"],
    "林俊杰": ["JJ Lin"],
    "陈奕迅": ["Eason Chan"],
    "王菲": ["Faye Wong"],
    "薛之谦": ["Joker Xue"],
    "张学友": ["Jacky Cheung"],
    "双笙": ["陈元汐", "双笙(陈元汐)"],
    "さユり": ["Sayuri"],
    "あたらよ": ["Atarayo"],
    "ユイカ": ["Yuika"],
}

SHORT_EDIT_RE = re.compile(
    r"(?:[-–—\s(\[（【]|\b)(?:anime\s*ver\.?|tv\s*size|tv\s*ver\.?|short\s*ver\.?|game\s*ver\.?|edit|アニメ\s*ver\.?)(?:[-–—\s)\]）】]|\b)",
    re.IGNORECASE,
)

ALBUM_WRAPPER_RE = re.compile(
    r"\s*(?:[-–—]\s*(?:single|ep)|[（(\[]\s*(?:single|ep)\s*[）)\]])\s*$",
    re.IGNORECASE,
)
VERSION_PAREN_NOISE_RE = re.compile(
    r"[（(\[].*?(?:live|remaster|版|伴奏|纯音乐|純音楽|翻唱|feat\.?|ft\.?).*?[）)\]]",
    re.IGNORECASE,
)
ANY_PAREN_RE = re.compile(r"\s*[（(][^）)]*[）)]\s*")
ANY_BRACKET_RE = re.compile(r"\s*[【\[][^】\]]*[】\]]\s*")
ARTIST_SPLIT_RE = re.compile(r"\s*(?:/|&|,|、|feat\.?|ft\.?|×| x )\s*", re.IGNORECASE)
TITLE_DASH_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:anime\s*ver\.?|tv\s*size|tv\s*ver\.?|short\s*ver\.?|game\s*ver\.?|full\s*ver\.?)\s*[-–—]?\s*$",
    re.IGNORECASE,
)
BARE_FEAT_SUFFIX_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s*.+$", re.IGNORECASE)
ALIAS_NOTE_RE = re.compile(
    r"(?:电影|动画|电视剧|网剧|游戏|综艺|番剧|剧场版|广播剧|广告|纪录片)[《「\"']|"
    r"(?:插曲|片尾曲|片头曲|主题曲|印象曲|推广曲|宣传曲|角色歌|原声|配乐|背景音乐|OP\d*|ED\d*|OST|BGM|テーマ|CMソング|オープニング|エンディング)",
    re.IGNORECASE,
)


def is_descriptive_alias(alias: str) -> bool:
    """Filter out NetEase alia commentary strings like '动画《剑来》片尾曲' or '电影《醉乡民谣》插曲'."""
    text = (alias or "").strip()
    if not text or len(text) > 48:
        return True
    return bool(ALIAS_NOTE_RE.search(text))


@dataclass
class MatcherConfig:
    preset: str = "balanced"  # strict | balanced | loose | custom
    auto_match_score: int = 82
    review_score: int = 55
    max_duration_diff_sec: float = 15.0
    exact_title_max_duration_diff_sec: float = 35.0
    min_title_sim: float = 0.55
    min_artist_sim: float = 0.45
    ambiguity_gap: int = 5
    strict_version_tags: bool = True
    allow_cross_title_duration_bridge: bool = True
    auto_match_duration_bridge: bool = True
    allow_tv_size_fallback: bool = True
    auto_match_tv_size_fallback: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_preset(cls, preset: str) -> "MatcherConfig":
        name = (preset or "balanced").strip().lower()
        if name == "strict":
            return cls(
                preset="strict",
                auto_match_score=88,
                review_score=60,
                max_duration_diff_sec=10.0,
                exact_title_max_duration_diff_sec=20.0,
                min_title_sim=0.65,
                min_artist_sim=0.55,
                ambiguity_gap=8,
                strict_version_tags=True,
                allow_cross_title_duration_bridge=True,
                auto_match_duration_bridge=False,
                allow_tv_size_fallback=False,
                auto_match_tv_size_fallback=False,
            )
        if name == "loose":
            return cls(
                preset="loose",
                auto_match_score=72,
                review_score=48,
                max_duration_diff_sec=25.0,
                exact_title_max_duration_diff_sec=60.0,
                min_title_sim=0.45,
                min_artist_sim=0.35,
                ambiguity_gap=3,
                strict_version_tags=True,
                allow_cross_title_duration_bridge=True,
                auto_match_duration_bridge=True,
                allow_tv_size_fallback=True,
                auto_match_tv_size_fallback=True,
            )
        return cls(preset="balanced")

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "MatcherConfig":
        if not isinstance(raw, dict):
            return cls.from_preset("balanced")
        preset = str(raw.get("preset") or "balanced").lower()
        base = cls.from_preset(preset if preset in ("strict", "balanced", "loose") else "balanced")
        if preset in ("strict", "balanced", "loose") and len(raw) == 1:
            return base
        return cls(
            preset=preset if preset in ("strict", "balanced", "loose", "custom") else "custom",
            auto_match_score=max(55, min(98, int(raw.get("auto_match_score", base.auto_match_score)))),
            review_score=max(35, min(85, int(raw.get("review_score", base.review_score)))),
            max_duration_diff_sec=max(3.0, min(60.0, float(raw.get("max_duration_diff_sec", base.max_duration_diff_sec)))),
            exact_title_max_duration_diff_sec=max(
                5.0,
                min(120.0, float(raw.get("exact_title_max_duration_diff_sec", base.exact_title_max_duration_diff_sec))),
            ),
            min_title_sim=max(0.30, min(0.95, float(raw.get("min_title_sim", base.min_title_sim)))),
            min_artist_sim=max(0.20, min(0.90, float(raw.get("min_artist_sim", base.min_artist_sim)))),
            ambiguity_gap=max(0, min(20, int(raw.get("ambiguity_gap", base.ambiguity_gap)))),
            strict_version_tags=bool(raw.get("strict_version_tags", base.strict_version_tags)),
            allow_cross_title_duration_bridge=bool(
                raw.get("allow_cross_title_duration_bridge", base.allow_cross_title_duration_bridge)
            ),
            auto_match_duration_bridge=bool(
                raw.get("auto_match_duration_bridge", base.auto_match_duration_bridge)
            ),
            allow_tv_size_fallback=bool(raw.get("allow_tv_size_fallback", base.allow_tv_size_fallback)),
            auto_match_tv_size_fallback=bool(
                raw.get("auto_match_tv_size_fallback", base.auto_match_tv_size_fallback)
            ),
        )


MATCHER_PRESETS: Dict[str, Dict[str, Any]] = {
    "strict": MatcherConfig.from_preset("strict").to_dict(),
    "balanced": MatcherConfig.from_preset("balanced").to_dict(),
    "loose": MatcherConfig.from_preset("loose").to_dict(),
}


def _is_cjk_or_kana_or_hangul(ch: str) -> bool:
    code = ord(ch)
    return (
        (0x3040 <= code <= 0x30FF)  # Hiragana / Katakana
        or (0x3400 <= code <= 0x9FFF)  # CJK Unified Ideographs
        or (0xAC00 <= code <= 0xD7AF)  # Hangul
        or (0xF900 <= code <= 0xFAFF)  # CJK Compatibility Ideographs
    )


def _has_japanese_kana(text: str) -> bool:
    return any(0x3040 <= ord(ch) <= 0x30FF for ch in text)


def _has_hanzi(text: str) -> bool:
    return any((0x3400 <= ord(ch) <= 0x9FFF) or (0xF900 <= ord(ch) <= 0xFAFF) for ch in text)


def _is_latin_dominant(text: str) -> bool:
    alnum = [ch for ch in unicodedata.normalize("NFKC", text or "") if ch.isalnum()]
    if not alnum:
        return False
    latin = sum(1 for ch in alnum if ord(ch) < 0x0250)
    return (latin / len(alnum)) >= 0.65


def strip_non_alnum(value: str) -> str:
    out: List[str] = []
    for ch in value:
        if ch.isalnum() or _is_cjk_or_kana_or_hangul(ch):
            out.append(ch)
    return "".join(out)


def normalize_text(value: str, strip_version_parens: bool = True) -> str:
    if not value:
        return ""
    s = unicodedata.normalize("NFKC", value).lower()
    if strip_version_parens:
        s = VERSION_PAREN_NOISE_RE.sub("", s)
    return strip_non_alnum(s)


def simplify_title(title: str) -> str:
    s = ANY_PAREN_RE.sub(" ", title or "")
    s = ANY_BRACKET_RE.sub(" ", s)
    s = BARE_FEAT_SUFFIX_RE.sub("", s)
    s = TITLE_DASH_SUFFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def expand_artist_aliases(artist: str) -> List[str]:
    clean = strip_artist_brackets(artist)
    norm = normalize_text(clean)
    variants = [artist]
    if clean and clean not in variants:
        variants.append(clean)
    for key, aliases in ARTIST_ALIASES.items():
        if normalize_text(key) == norm:
            for a in aliases:
                if a not in variants:
                    variants.append(a)
        elif any(normalize_text(a) == norm for a in aliases):
            if key not in variants:
                variants.append(key)
    return variants


def strip_artist_brackets(artist: str) -> str:
    """Strip member/CV credit lists in brackets, e.g. '桜高軽音部 [平沢唯...(CV:...)]' -> '桜高軽音部'."""
    s = ANY_BRACKET_RE.sub(" ", artist or "")
    s = ANY_PAREN_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_short_edit_title(title: str) -> bool:
    return bool(SHORT_EDIT_RE.search(unicodedata.normalize("NFKC", title or "")))


def extract_version_tags(title: str) -> Set[str]:
    normalized = unicodedata.normalize("NFKC", title or "").lower()
    tags: Set[str] = set()
    for name, pattern in VERSION_PATTERNS:
        if pattern.search(normalized):
            tags.add(name)
    return tags


def album_is_title_wrapper(album: str, title: str) -> bool:
    if not album or not title:
        return True
    stripped = ALBUM_WRAPPER_RE.sub("", unicodedata.normalize("NFKC", album))
    norm_album = normalize_text(stripped)
    norm_title = normalize_text(title)
    return not norm_album or norm_album == norm_title


def romaji_normalized(value: str) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    roman = "".join(item.get("hepburn", "") for item in _KAKASI.convert(text))
    return normalize_text(unidecode(roman))


def pinyin_normalized(value: str) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    pinyin = "".join(lazy_pinyin(text, style=Style.NORMAL))
    return normalize_text(unidecode(pinyin))


def latinize_normalized(value: str, prefer_japanese: bool = False) -> str:
    """Cross-script transliteration (Japanese Romaji / Chinese Pinyin / Latin ASCII)."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    if prefer_japanese or _has_japanese_kana(text):
        return romaji_normalized(text)
    if _has_hanzi(text):
        return pinyin_normalized(text)
    return normalize_text(unidecode(text))


def edit_distance(left: str, right: str) -> int:
    n, m = len(left), len(right)
    if n == 0:
        return m
    if m == 0:
        return n
    prev = list(range(m + 1))
    curr = [0] * (m + 1)
    for i in range(n):
        curr[0] = i + 1
        lc = left[i]
        for j in range(m):
            cost = 0 if lc == right[j] else 1
            curr[j + 1] = min(curr[j] + 1, prev[j + 1] + 1, prev[j] + cost)
        prev, curr = curr, prev
    return prev[m]


def _pair_sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        containment = min(len(a), len(b)) / max(len(a), len(b))
        return max(containment, 0.85 if min(len(a), len(b)) >= 4 and containment >= 0.5 else containment)
    return 1.0 - (edit_distance(a, b) / max(len(a), len(b)))


def text_similarity(left: str, right: str, prefer_japanese: bool = False) -> float:
    a = normalize_text(left)
    b = normalize_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0

    raw_sim = _pair_sim(a, b)

    # IMPORTANT: Only apply phonetic transliteration (Pinyin / Romaji) when scripts differ!
    # Comparing two purely Chinese strings via Pinyin causes false collisions like "九张机"(jiuzhangji) vs "换季"(huanji).
    left_has_cjk = _has_hanzi(left) or _has_japanese_kana(left)
    right_has_cjk = _has_hanzi(right) or _has_japanese_kana(right)
    left_latin = _is_latin_dominant(left)
    right_latin = _is_latin_dominant(right)

    # Cross-script: one side is CJK/Kana and the other is Latin/Romaji, OR one side is Kana and the other is Kanji/Latin
    cross_script = (
        (left_has_cjk and right_latin)
        or (right_has_cjk and left_latin)
        or (_has_japanese_kana(left) != _has_japanese_kana(right))
    )
    if not cross_script:
        # Still handle simplified/traditional Hanzi pairs via exact phonetic match only if lengths match and raw_sim >= 0.5
        if _has_hanzi(left) and _has_hanzi(right) and len(a) == len(b):
            if pinyin_normalized(left) == pinyin_normalized(right) and raw_sim >= 0.34:
                return 0.96
        return raw_sim

    best = raw_sim
    # Try Japanese Romaji whenever Japanese context or Kanji+Latin is involved
    if prefer_japanese or _has_japanese_kana(left) or _has_japanese_kana(right) or (
        (_has_hanzi(left) and right_latin) or (_has_hanzi(right) and left_latin)
    ):
        best = max(best, _pair_sim(romaji_normalized(left), romaji_normalized(right)))

    # Try Chinese Pinyin for Hanzi <-> Latin
    if (_has_hanzi(left) and right_latin) or (_has_hanzi(right) and left_latin):
        best = max(best, _pair_sim(pinyin_normalized(left), pinyin_normalized(right)))

    # Pure ASCII diacritics fallback
    best = max(best, _pair_sim(normalize_text(unidecode(left)), normalize_text(unidecode(right))))
    return best


def split_artists(artist_str: str) -> List[str]:
    if not artist_str:
        return []
    cleaned = strip_artist_brackets(artist_str)
    parts = [p.strip() for p in ARTIST_SPLIT_RE.split(cleaned or artist_str) if p.strip()]
    return parts or [cleaned or artist_str.strip()]


def _token_order_artist_sim(left: str, right: str, prefer_japanese: bool = False) -> float:
    """Handle Given/Family name inversion (e.g. 當山みれい <-> Mirei Touyama) and single-name aliases (當山みれい <-> MIREI)."""
    def to_tokens(s: str) -> List[str]:
        text = unicodedata.normalize("NFKC", s or "")
        if prefer_japanese or _has_japanese_kana(text) or _has_hanzi(text):
            if prefer_japanese or _has_japanese_kana(text):
                parts = [item.get("hepburn", "") for item in _KAKASI.convert(text)]
                raw = " ".join(parts)
            else:
                raw = " ".join(lazy_pinyin(text, style=Style.NORMAL))
        else:
            raw = unidecode(text)
        return [t for t in re.findall(r"[a-z0-9]+", raw.lower()) if t]

    t1 = to_tokens(left)
    t2 = to_tokens(right)
    if not t1 or not t2:
        return 0.0
    if sorted(t1) == sorted(t2):
        return 1.0
    # Reversed full name string (e.g. ["touyama", "mirei"] vs ["mirei", "touyama"])
    s1 = "".join(sorted(t1))
    s2 = "".join(sorted(t2))
    order_sim = _pair_sim(s1, s2)
    # Single-word official stage name matching given/family token (e.g. "mirei" in ["touyama", "mirei"])
    set1, set2 = set(t1), set(t2)
    if (len(t2) == 1 and len(t2[0]) >= 4 and t2[0] in set1) or (len(t1) == 1 and len(t1[0]) >= 4 and t1[0] in set2):
        return max(order_sim, 0.78)
    return order_sim


def artist_similarity(wanted_artists: List[str], candidate_artist: str, prefer_japanese: bool = False) -> float:
    if not wanted_artists or not candidate_artist:
        return 0.0
    cand_clean = strip_artist_brackets(candidate_artist)
    wanted_full = " ".join(wanted_artists)

    best = max(
        text_similarity(wanted_full, candidate_artist, prefer_japanese=prefer_japanese),
        text_similarity(wanted_full, cand_clean, prefer_japanese=prefer_japanese),
    )

    cand_parts = split_artists(candidate_artist)
    for wa in wanted_artists:
        for wa_var in expand_artist_aliases(wa):
            for cp in cand_parts:
                sim = text_similarity(wa_var, cp, prefer_japanese=prefer_japanese)
                if sim > best:
                    best = sim
                tok_sim = _token_order_artist_sim(wa_var, cp, prefer_japanese=prefer_japanese)
                if tok_sim > best:
                    best = tok_sim
    return best


def _track_is_japanese_context(track: NetEaseTrack) -> bool:
    fields = [track.title, track.artist, track.album] + list(track.aliases)
    return any(_has_japanese_kana(f) for f in fields if f)


def build_search_plans(track: NetEaseTrack) -> List[Dict[str, str]]:
    """Build lean, high-yield deduplicated search plans (3-5 queries max to avoid Apple 429)."""
    jp_context = _track_is_japanese_context(track)
    primary = (track.title or "").strip()
    simplified = simplify_title(primary)

    # Prefer simplified title if primary has parenthetical noise; keep original as secondary if different
    core_title = simplified or primary
    real_aliases: List[str] = []
    for alias in track.aliases:
        clean_alias = alias.strip()
        if clean_alias and not is_descriptive_alias(clean_alias):
            simp_a = simplify_title(clean_alias) or clean_alias
            if simp_a not in real_aliases and normalize_text(simp_a) != normalize_text(core_title):
                real_aliases.append(simp_a)

    primary_artist = track.artists[0] if track.artists else track.artist
    plans: List[Dict[str, str]] = []
    seen: Set[str] = set()

    def add_plan(query: str, label: str, lang: str = "") -> None:
        q = re.sub(r"\s+", " ", query).strip()
        key = f"{q.lower()}|{lang}"
        if q and key not in seen:
            seen.add(key)
            plans.append({"query": q, "label": label, "lang": lang})

    # 1. Core title + primary artist (highest hit rate — resolves ~80%+ on the very first call!)
    if primary_artist:
        add_plan(f"{core_title} {primary_artist}", "title_artist")
        # If artist has a known Apple Music canonical alias (e.g. ずっと真夜中でいいのに。 -> ZUTOMAYO), search it right away!
        alias_artists = [a for a in expand_artist_aliases(primary_artist) if normalize_text(a) != normalize_text(primary_artist)]
        if alias_artists:
            add_plan(f"{core_title} {alias_artists[0]}", "title_artist_alias")
        if primary != core_title:
            add_plan(f"{primary} {primary_artist}", "orig_title_artist")
    else:
        add_plan(core_title, "title_only")

    # 2. Title-only query early! (Solves bracketed CV artists like 桜高軽音部 AND English-translated singles like カタチのないもの)
    if primary_artist:
        add_plan(core_title, "title_only")

    # 3. Real song alias + primary artist (e.g. Give Me Life, 夜に駆ける)
    for alias in real_aliases[:1]:
        if primary_artist:
            add_plan(f"{alias} {primary_artist}", "alias_artist")
        else:
            add_plan(alias, "alias_only")

    # 4. Japanese Romaji artist fallback or reversed order
    if jp_context and primary_artist:
        romaji_artist = " ".join(
            item.get("hepburn", "") for item in _KAKASI.convert(primary_artist)
        ).strip()
        if romaji_artist and romaji_artist.lower() != primary_artist.lower():
            add_plan(f"{core_title} {romaji_artist}", "title_romaji_artist")
    elif primary_artist:
        add_plan(f"{primary_artist} {core_title}", "artist_title")

    return plans[:5]


@dataclass
class ScoredCandidate:
    track: AppleTrack
    score: int
    title_sim: float
    artist_sim: float
    album_sim: float
    duration_delta_ms: int
    reason: str = ""
    is_duration_bridge: bool = False
    is_tv_size_fallback: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = self.track.to_dict()
        d["score"] = self.score
        d["title_sim"] = round(self.title_sim, 3)
        d["artist_sim"] = round(self.artist_sim, 3)
        d["album_sim"] = round(self.album_sim, 3)
        d["duration_delta_ms"] = self.duration_delta_ms
        d["reason"] = self.reason
        return d


@dataclass
class MatchDecision:
    status: str  # "matched", "review", "unmatched"
    best: Optional[ScoredCandidate] = None
    candidates: List[ScoredCandidate] = field(default_factory=list)
    reason: str = ""


def score_candidate(
    source: NetEaseTrack,
    candidate: AppleTrack,
    result_index: int = 0,
    config: Optional[MatcherConfig] = None,
) -> Optional[ScoredCandidate]:
    """Score an Apple Music candidate against a NetEase track using TransLyric-inspired guards."""
    cfg = config or MatcherConfig()
    jp_context = _track_is_japanese_context(source)

    src_tags = extract_version_tags(source.title)
    cand_tags = extract_version_tags(candidate.title)
    if cfg.strict_version_tags and cand_tags != src_tags:
        return None

    # Compare against primary title, simplified title, and NetEase alia/tns
    title_pool = [source.title, simplify_title(source.title)] + list(source.aliases)
    title_sim = max(
        (text_similarity(t, candidate.title, prefer_japanese=jp_context) for t in title_pool if t),
        default=0.0,
    )

    wanted_artists = source.artists or split_artists(source.artist)
    art_sim = artist_similarity(wanted_artists, candidate.artist, prefer_japanese=jp_context)

    album_independent = not album_is_title_wrapper(source.album, source.title)
    alb_sim = (
        text_similarity(source.album, candidate.album, prefer_japanese=jp_context)
        if (album_independent and candidate.album)
        else 0.0
    )

    # Strict anti-collision guard: reject unrelated artist unless independent album is near-exact
    min_art_gate = max(0.25, cfg.min_artist_sim - 0.12)
    if wanted_artists and art_sim < min_art_gate and alb_sim < 0.78:
        return None

    has_durations = source.duration_ms > 0 and candidate.duration_ms > 0
    delta_ms = abs(source.duration_ms - candidate.duration_ms) if has_durations else 0

    max_regular_ms = int(cfg.max_duration_diff_sec * 1000)
    max_exact_ms = int(cfg.exact_title_max_duration_diff_sec * 1000)

    # Exact title + exact artist allows wider duration tolerance (e.g., OST vs Single outro difference like 九张机)
    exact_identity = title_sim >= 0.92 and (not wanted_artists or art_sim >= 0.85)
    strict_exact_identity = title_sim >= 0.95 and (not wanted_artists or art_sim >= 0.95)
    tv_size_fallback = (
        cfg.allow_tv_size_fallback
        and is_short_edit_title(source.title)
        and not is_short_edit_title(candidate.title)
        and title_sim >= 0.90
        and art_sim >= 0.85
        and has_durations
        and candidate.duration_ms > source.duration_ms
        and delta_ms <= 120000
    )

    if has_durations:
        if tv_size_fallback:
            pass
        elif exact_identity and delta_ms <= max_exact_ms:
            pass
        elif delta_ms > max_regular_ms:
            return None

    # Duration points (0..40)
    if not has_durations:
        duration_points = 20
    elif delta_ms <= 2000:
        duration_points = 40
    elif delta_ms <= 4000:
        duration_points = 36
    elif delta_ms <= 8000:
        duration_points = 28
    elif delta_ms <= max_regular_ms:
        duration_points = 18
    elif exact_identity and delta_ms <= max_exact_ms:
        duration_points = 24 if strict_exact_identity else 14
    else:
        duration_points = 10

    title_points = int(round(title_sim * 35.0))
    artist_points = int(round(art_sim * 25.0)) if wanted_artists else 15
    album_points = int(round(alb_sim * 15.0)) if album_independent else 0
    rank_points = max(0, 5 - min(result_index, 5))

    # Cross-title duration bridge (handles English-translated titles on Apple Music like カタチのないもの -> Something Without Shape)
    duration_bridge = (
        cfg.allow_cross_title_duration_bridge
        and has_durations
        and delta_ms <= 1200
        and art_sim >= 0.85
        and title_sim < 0.45
        and (
            (album_independent and alb_sim >= 0.72)
            or (result_index <= 2 and delta_ms <= 800 and art_sim >= 0.95)
        )
    )

    if title_sim < 0.40 and not duration_bridge:
        return None

    total = duration_points + title_points + artist_points + album_points + rank_points

    # Version tag mismatch penalty when strict_version_tags is disabled
    if not cfg.strict_version_tags and cand_tags != src_tags:
        total -= 18

    # Cap score when duration differs noticeably unless exact identity
    if has_durations and delta_ms > 4000 and not exact_identity:
        total = min(total, cfg.auto_match_score - 1)
    if has_durations and exact_identity and delta_ms > max_regular_ms:
        if strict_exact_identity and delta_ms <= max_exact_ms:
            # Honor user's exact_title_max_duration_diff_sec slider for true exact title+artist matches
            total = min(total, 87) if alb_sim < 0.70 else total
        else:
            # Fuzzy artist similarity (e.g. 85%) with large duration diff stays in review to block covers
            total = min(total, cfg.auto_match_score - 2)

    if tv_size_fallback:
        total = 78 if not cfg.auto_match_tv_size_fallback else max(cfg.auto_match_score + 2, 84)

    if duration_bridge:
        if cfg.auto_match_duration_bridge and delta_ms <= 800 and art_sim >= 0.95 and result_index <= 1:
            total = max(cfg.auto_match_score + 3, 86)
        else:
            total = min(max(total, 72), cfg.auto_match_score - 2)

    reason = (
        f"标题 {int(title_sim*100)}% · 歌手 {int(art_sim*100)}% · "
        f"时长差 {delta_ms/1000:.1f}s"
        + (f" · 专辑 {int(alb_sim*100)}%" if album_independent and alb_sim > 0 else "")
    )
    if duration_bridge:
        reason = f"跨语种时长桥接：{reason}"
    elif tv_size_fallback:
        reason = f"TV/Anime 版回退完整版：{reason}"

    return ScoredCandidate(
        track=candidate,
        score=total,
        title_sim=title_sim,
        artist_sim=art_sim,
        album_sim=alb_sim,
        duration_delta_ms=delta_ms,
        reason=reason,
        is_duration_bridge=duration_bridge,
        is_tv_size_fallback=tv_size_fallback,
    )


def decide_match(
    source: NetEaseTrack,
    scored: List[ScoredCandidate],
    config: Optional[MatcherConfig] = None,
) -> MatchDecision:
    cfg = config or MatcherConfig()
    if not scored:
        return MatchDecision(status="unmatched", reason="Apple Music 目录未找到符合版本与时长条件的候选")

    # Deduplicate by catalog song ID, keeping highest score
    by_id: Dict[str, ScoredCandidate] = {}
    for cand in scored:
        prev = by_id.get(cand.track.id)
        if prev is None or cand.score > prev.score:
            by_id[cand.track.id] = cand

    ranked = sorted(
        by_id.values(),
        key=lambda c: (c.score, -c.duration_delta_ms, c.title_sim, c.artist_sim),
        reverse=True,
    )
    top5 = ranked[:5]
    best = top5[0]
    second = top5[1] if len(top5) > 1 else None

    # Check ambiguity between distinct recordings
    ambiguous = False
    if second is not None:
        same_recording = (
            normalize_text(best.track.title) == normalize_text(second.track.title)
            and normalize_text(best.track.artist) == normalize_text(second.track.artist)
            and abs(best.track.duration_ms - second.track.duration_ms) <= 2000
        )
        if not same_recording and (best.score - second.score) < cfg.ambiguity_gap and best.score < 95:
            ambiguous = True

    # Special approval path for unambiguous cross-title duration bridge (e.g. English-translated Single on Apple Music)
    bridge_ok = (
        best.is_duration_bridge
        and cfg.auto_match_duration_bridge
        and not ambiguous
        and best.score >= cfg.auto_match_score
        and best.artist_sim >= 0.95
        and best.duration_delta_ms <= 800
    )

    tv_ok = (
        best.is_tv_size_fallback
        and cfg.auto_match_tv_size_fallback
        and not ambiguous
        and best.score >= cfg.auto_match_score
    )

    normal_ok = (
        not best.is_duration_bridge
        and not best.is_tv_size_fallback
        and best.score >= cfg.auto_match_score
        and not ambiguous
        and best.title_sim >= cfg.min_title_sim
        and (
            best.artist_sim >= cfg.min_artist_sim
            # Album-verified localized artist bypass (e.g., exact title + exact duration + exact independent album)
            or (
                best.title_sim >= 0.95
                and best.album_sim >= 0.85
                and best.duration_delta_ms <= 1500
                and best.score >= 95
                and best.artist_sim >= 0.30
            )
        )
    )

    if normal_ok or bridge_ok or tv_ok:
        return MatchDecision(
            status="matched",
            best=best,
            candidates=top5,
            reason=f"高置信度匹配（{best.score} 分）：{best.reason}",
        )

    if best.score >= cfg.review_score:
        why = "前两名候选分差过小，存在歧义" if ambiguous else f"置信度中等（{best.score} 分），建议人工确认"
        return MatchDecision(
            status="review",
            best=best,
            candidates=top5,
            reason=f"{why} · {best.reason}",
        )

    return MatchDecision(
        status="unmatched",
        best=None,
        candidates=top5,
        reason=f"最高候选得分仅 {best.score} 分，低于安全阈值（{cfg.review_score}）",
    )


class TrackMatcher:
    """Orchestrates multi-plan Apple Music search + configurable TransLyric-grade scoring."""

    def __init__(self, apple_client: AppleMusicClient, config: Optional[MatcherConfig] = None):
        self.apple_client = apple_client
        self.config = config or MatcherConfig()

    async def match_track(self, source: NetEaseTrack, storefront: Optional[str] = None) -> MatchDecision:
        sf = (storefront or self.apple_client.storefront or "cn").lower()
        plans = build_search_plans(source)
        all_scored: List[ScoredCandidate] = []

        for plan_idx, plan in enumerate(plans):
            results = await self.apple_client.search_catalog(
                term=plan["query"],
                limit=15,
                storefront=sf,
                lang=plan.get("lang", ""),
            )
            for idx, cand in enumerate(results):
                scored = score_candidate(source, cand, result_index=idx, config=self.config)
                if scored is not None:
                    all_scored.append(scored)

            # Early exit once we have an unambiguous high-confidence hit
            decision = decide_match(source, all_scored, config=self.config)
            if decision.status == "matched" and decision.best and decision.best.score >= 86:
                return decision
            if decision.status == "matched" and plan_idx >= 1:
                return decision

        return decide_match(source, all_scored, config=self.config)
