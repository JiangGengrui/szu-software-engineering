"""Pure-Python Trie DFA sensitive-word filter with obfuscation-resilient O(n) scanning."""
import unicodedata
from collections.abc import Iterable
from typing import Any

from flask import has_app_context
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from .common import MAX_ID, fail, iso, now, text
from .models import SensitiveWord, db

DEFAULT_SENSITIVE_WORDS: tuple[str, ...] = (
    "赌博",
    "刷单诈骗",
    "违禁品",
    "代考作弊",
    "色情低俗",
    "非法集资",
    "人身攻击",
)
MAX_OBFUSCATION_GAP = 6


def _is_noise_char(ch: str) -> bool:
    """Return True for whitespace, zero-width, control, symbol, or punctuation separators."""
    if ch.isspace():
        return True
    category = unicodedata.category(ch)
    return bool(category) and category[0] in ("P", "S", "Z", "C")


def _normalize_word(word: str) -> str:
    return "".join(ch.lower() for ch in word if not _is_noise_char(ch))


class _TrieNode:
    __slots__ = ("children", "word")

    def __init__(self) -> None:
        self.children: dict[str, _TrieNode] = {}
        self.word: str | None = None


class DFAMatcher:
    """Trie-based deterministic finite automaton for linear-time sensitive word matching."""

    def __init__(self, words: Iterable[str]) -> None:
        self._root = _TrieNode()
        self._max_len = 0
        for word in words:
            self.add_word(word)

    def add_word(self, word: str) -> None:
        cleaned = word.strip()
        normalized = _normalize_word(cleaned)
        if not normalized:
            return
        node = self._root
        for ch in normalized:
            nxt = node.children.get(ch)
            if nxt is None:
                nxt = _TrieNode()
                node.children[ch] = nxt
            node = nxt
        if node.word is None:
            node.word = cleaned
        self._max_len = max(self._max_len, len(normalized))

    def find_spans(self, value: str) -> list[tuple[int, int, str]]:
        """Find non-overlapping matched spans (start, end, word) in O(n) time."""
        if not value or self._max_len == 0:
            return []
        filtered: list[tuple[str, int]] = [
            (ch.lower(), idx) for idx, ch in enumerate(value) if not _is_noise_char(ch)
        ]
        total = len(filtered)
        spans: list[tuple[int, int, str]] = []
        pos = 0
        while pos < total:
            node = self._root
            best_end_pos = -1
            best_word: str | None = None
            prev_orig = filtered[pos][1]
            scan = pos
            while scan < total:
                ch, orig_idx = filtered[scan]
                if scan > pos and (orig_idx - prev_orig - 1) > MAX_OBFUSCATION_GAP:
                    break
                nxt = node.children.get(ch)
                if nxt is None:
                    break
                node = nxt
                prev_orig = orig_idx
                if node.word is not None:
                    best_end_pos = scan
                    best_word = node.word
                scan += 1
            if best_word is not None and best_end_pos >= pos:
                start_orig = filtered[pos][1]
                end_orig = filtered[best_end_pos][1] + 1
                spans.append((start_orig, end_orig, best_word))
                pos = best_end_pos + 1
            else:
                pos += 1
        return spans

    def check_hits(self, value: str) -> list[str]:
        hits: list[str] = []
        seen: set[str] = set()
        for _, _, word in self.find_spans(value):
            if word not in seen:
                seen.add(word)
                hits.append(word)
        return hits

    def mask(self, value: str, replacement: str = "*") -> tuple[str, list[str]]:
        spans = self.find_spans(value)
        if not spans:
            return value, []
        chars = list(value)
        hits: list[str] = []
        seen: set[str] = set()
        for start, end, word in spans:
            for idx in range(start, end):
                chars[idx] = replacement
            if word not in seen:
                seen.add(word)
                hits.append(word)
        return "".join(chars), hits


def active_words() -> list[str]:
    """Merge built-in default words with enabled database SensitiveWord rows."""
    words: list[str] = list(DEFAULT_SENSITIVE_WORDS)
    seen: set[str] = set(words)
    if has_app_context():
        try:
            rows = db.session.scalars(
                select(SensitiveWord.word)
                .where(SensitiveWord.enabled.is_(True))
                .order_by(SensitiveWord.id.asc())
            )
            for item in rows:
                cleaned = item.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    words.append(cleaned)
        except OperationalError:
            pass
    return words


def check_text_hits(value: str) -> list[str]:
    """Return unique matched sensitive words in appearance order."""
    if not value:
        return []
    return DFAMatcher(active_words()).check_hits(value)


def mask_text(value: str) -> tuple[str, list[str]]:
    """Mask every matched sensitive span with '*' and return (masked_text, hits)."""
    if not value:
        return value, []
    return DFAMatcher(active_words()).mask(value)


def ensure_clean_text(value: str, label: str = "内容") -> None:
    """Reject text containing active sensitive words with BusinessError(1001)."""
    hits = check_text_hits(value)
    if hits:
        fail(1001, f"{label}包含敏感词（{hits[0]}），请修改后重试")


def list_words() -> list[dict[str, Any]]:
    """List admin-managed sensitive word rows ordered newest first."""
    rows = db.session.scalars(select(SensitiveWord).order_by(SensitiveWord.id.desc()))
    return [
        {
            "id": row.id,
            "word": row.word,
            "category": row.category,
            "enabled": row.enabled,
            "created_at": iso(row.created_at),
        }
        for row in rows
    ]


def add_word(word: str, category: str = "custom") -> SensitiveWord:
    """Validate and persist a custom sensitive word."""
    cleaned = text(word).strip()
    if not 1 <= len(cleaned) <= 40:
        fail(1001, "敏感词须为1—40字")
    if not _normalize_word(cleaned):
        fail(1001, "敏感词必须包含有效文字或数字")
    cat = text(category).strip() or "custom"
    if len(cat) > 20:
        fail(1001, "敏感词分类不能超过20字")
    existing = db.session.scalar(select(SensitiveWord).where(SensitiveWord.word == cleaned))
    if existing is not None:
        if not existing.enabled:
            existing.enabled = True
            existing.category = cat
            db.session.flush()
            return existing
        fail(1005, "该敏感词已存在")
    entry = SensitiveWord(word=cleaned, category=cat, enabled=True, created_at=now())
    db.session.add(entry)
    db.session.flush()
    return entry


def delete_word(word_id: int) -> None:
    """Delete a custom sensitive word row by id."""
    entry = db.session.get(SensitiveWord, word_id) if 1 <= word_id <= MAX_ID else None
    if entry is None:
        fail(1004, "敏感词不存在")
    db.session.delete(entry)
    db.session.flush()
