"""Whole-word title matching against an editable keyword list.

Rules:
- case-insensitive via casefold
- apostrophes ' ’ ʼ ` (and similar) are treated as the same character
- a keyword must appear as a whole word: bounded by non-letter characters
  (Unicode-aware), so "Валки" does not match inside another word, while
  "Харків" matches the word "Харків" but not "Харківський".
- a keyword that ends with "*" is a word-prefix wildcard: "одесит*" matches
  одесит, одеситам, одеситів, одеситку ... (any letters after the stem; the stem
  still starts at a word boundary). Used for declined forms the plain list misses.
- next to every keyword file an optional "<name>_extra.txt" is read as well
  (same format) - a supplement kept apart from the user's own list.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# Common apostrophe / typographic variants
_APOSTROPHES = dict.fromkeys(
    map(ord, "'’ʼ`´ʹʻʾʿˈ՚＇′ꞌ"),
    "'",
)

# Unicode letters: \w minus digits and underscore
_LETTER = r"[^\W\d_]"


def normalize_match_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.translate(_APOSTROPHES)
    return text.casefold()


def load_title_keywords(path: str | Path) -> list[str]:
    path = Path(path)
    raws = [path.read_text(encoding="utf-8")]
    extra = path.with_name(f"{path.stem}_extra{path.suffix}")
    if extra.is_file():
        raws.append(extra.read_text(encoding="utf-8"))
    seen: set[str] = set()
    keywords: list[str] = []
    for raw in raws:
        for line in raw.splitlines():
            word = line.strip()
            if not word or word.startswith("#"):
                continue
            key = normalize_match_text(word)
            if key and key not in seen:
                seen.add(key)
                keywords.append(word)
    return keywords


def _word_pattern(keyword: str) -> re.Pattern[str]:
    norm = normalize_match_text(keyword)
    if norm.endswith("*") and len(norm) > 1:
        return re.compile(
            rf"(?<!{_LETTER}){re.escape(norm[:-1])}{_LETTER}*(?!{_LETTER})",
            flags=re.UNICODE,
        )
    return re.compile(
        rf"(?<!{_LETTER}){re.escape(norm)}(?!{_LETTER})",
        flags=re.UNICODE,
    )


class CompiledKeywords(list):
    """List of (keyword, pattern) plus optional exclusion guards.

    A guard is a regex for a phrase in which a keyword does NOT mean the region
    (e.g. "Південна Корея", "Подільський район Києва"). Guarded spans are blanked
    out of the title before keyword matching, so the same title still matches
    on any other, unguarded keyword.
    """

    guards: list[tuple[str, re.Pattern[str]]]

    def __init__(self, items=(), guards=None):
        super().__init__(items)
        self.guards = list(guards or [])


def load_title_guards(path: str | Path | None) -> list[str]:
    """One regex per line (matched against the casefolded, apostrophe-normalized title)."""
    if not path or not Path(path).is_file():
        return []
    out: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def compile_guard(expr: str) -> re.Pattern[str]:
    # Same normalization as titles; \b is unreliable next to apostrophes, so callers
    # write explicit letter boundaries where needed.
    return re.compile(normalize_match_text(expr), flags=re.UNICODE)


def compile_keywords(keywords: list[str], guards: list[str] | None = None) -> list[tuple[str, re.Pattern[str]]]:
    items = [(kw, _word_pattern(kw)) for kw in keywords]
    if not guards:
        return items
    return CompiledKeywords(items, [(g, compile_guard(g)) for g in guards])


def apply_guards(norm: str, compiled) -> tuple[str, list[str]]:
    """Blank out guarded spans of a normalized title. Returns (text, guards that fired)."""
    fired: list[str] = []
    for expr, rx in getattr(compiled, "guards", None) or []:
        if rx.search(norm):
            fired.append(expr)
            norm = rx.sub(lambda m: " " * len(m.group(0)), norm)
    return norm, fired


class MatchAllKeywords(CompiledKeywords):
    """Stand-in for a national/world feed with no title keyword filter.

    Region config `title_keyword_filter: false` uses this instead of a keyword
    list: every non-empty title matches, nothing is guarded, no near-misses.
    """

    match_all = True

    def __init__(self):
        super().__init__([("*", re.compile(""))], [])


def title_match(title: str, compiled: list[tuple[str, re.Pattern[str]]]) -> str | None:
    """Return the first keyword that matches the title, or None."""
    if getattr(compiled, "match_all", False):
        return "*" if (title or "").strip() else None
    if not title or not compiled:
        return None
    norm = normalize_match_text(title)
    if getattr(compiled, "guards", None):
        norm, _ = apply_guards(norm, compiled)
    for keyword, pattern in compiled:
        if pattern.search(norm):
            return keyword
    return None


def guarded_out(title: str, compiled) -> list[str]:
    """Guards that turned a would-be match into a non-match (for logging)."""
    if not title or not getattr(compiled, "guards", None):
        return []
    norm = normalize_match_text(title)
    if not any(p.search(norm) for _, p in compiled):
        return []
    masked, fired = apply_guards(norm, compiled)
    if any(p.search(masked) for _, p in compiled):
        return []
    return fired


def title_words(title: str) -> list[str]:
    norm = normalize_match_text(title)
    return re.findall(rf"{_LETTER}+(?:'{_LETTER}+)*", norm, flags=re.UNICODE)


def near_misses(title: str, compiled: list[tuple[str, re.Pattern[str]]], min_stem: int = 5) -> list[str]:
    """Words in the title that look like a declined form of a keyword but did not match.

    Used only for reporting missing grammatical forms (e.g. Харківщини vs Харківщина).
    """
    if title_match(title, compiled):
        return []
    words = title_words(title)
    norms = [(kw, normalize_match_text(kw).rstrip("*")) for kw, _ in compiled]
    found: list[str] = []
    seen: set[str] = set()
    for word in words:
        if len(word) < min_stem:
            continue
        best = None
        best_score = 0
        for kw, nkw in norms:
            if word == nkw:
                continue
            score = 0
            if len(nkw) >= min_stem and (word.startswith(nkw) or nkw.startswith(word)):
                score = min(len(word), len(nkw))
            else:
                stem = min(len(word), len(nkw), 8)
                if stem >= min_stem and word[:stem] == nkw[:stem]:
                    score = stem
            if score > best_score:
                best = kw
                best_score = score
        if best:
            key = f"{word} ~ {best}"
            if key not in seen:
                seen.add(key)
                found.append(key)
    return found
