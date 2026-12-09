import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256

from app.core.config import settings

_WORDS_PER_TOKEN = 0.75
_NUMBER = r"\d{1,4}(?:\.\d{1,4}){0,5}(?:\s*\([a-z0-9]{1,5}\)){0,4}"
_NUMBERED_LINE = re.compile(
    rf"^(?P<label>(?:section|clause|article)\s+)?(?P<number>{_NUMBER})"
    r"(?P<separator>[.):]\s+|\s+|$)(?P<body>.*)$",
    re.I,
)
_SUBCLAUSE = re.compile(r"^(\([a-z0-9]{1,3}\))\s+", re.I)
_REFERENCE = re.compile(rf"(?:\b(?:section|clause|article)\s+|§\s*)({_NUMBER})(?![\w(]|\.\d)", re.I)


def clause_references(question: str) -> list[str]:
    return list(dict.fromkeys(_clause_number(match[1]) for match in _REFERENCE.finditer(question)))[
        :5
    ]


def _clause_number(value: str) -> str:
    return re.sub(r"\s+", "", value.lower())


def chunk_signature() -> str:
    settings_key = f"clause:2:{settings.chunk_tokens}:{settings.chunk_overlap_tokens}"
    return sha256(settings_key.encode()).hexdigest()


@dataclass
class TextBlock:
    text: str
    page: int | None = None
    heading: bool = False
    table: bool = False


@dataclass
class Chunk:
    index: int
    content: str
    token_count: int
    page_number: int | None
    section: str | None
    clause_number: str | None
    page_breaks: list[list[int]] | None


def _title(body: str) -> str | None:
    first = re.split(r"[.:]\s+|[.:]$", body, maxsplit=1)[0]
    if first and len(first.split()) <= 12 and (first.isupper() or first.istitle()):
        return first
    return None


def _split_clause(
    lines: list[tuple[str, int | None]], limit: int, overlap: int
) -> Iterator[tuple[str, int, int | None, list[list[int]] | None]]:
    pieces = []
    page_starts = []
    offset = 0
    previous_page = None
    for line, page in lines:
        if page is not None and page != previous_page:
            page_starts.append([offset, page])
        pieces.append(line)
        offset += len(line) + 1
        previous_page = page

    text = "\n".join(pieces)
    words = list(re.finditer(r"\S+", text))
    start = 0
    while start < len(words):
        end = min(start + limit, len(words))
        if end < len(words):
            for boundary in range(end, start + limit * 2 // 3, -1):
                left, right = words[boundary - 1], words[boundary]
                if (
                    left.group().endswith((".", "!", "?", ";"))
                    or "\n" in text[left.end() : right.start()]
                ):
                    end = boundary
                    break
        first, last = words[start].start(), words[end - 1].end()
        page = next((p for pos, p in reversed(page_starts) if pos <= first), None)
        breaks = [[pos - first, p] for pos, p in page_starts if first < pos < last]
        yield text[first:last], end - start, page, breaks or None
        if end == len(words):
            break
        start = end - overlap


def chunk_blocks(
    blocks: list[TextBlock],
    *,
    chunk_tokens: int | None = None,
    overlap_tokens: int | None = None,
) -> list[Chunk]:
    size = chunk_tokens if chunk_tokens is not None else settings.chunk_tokens
    overlap_size = overlap_tokens if overlap_tokens is not None else settings.chunk_overlap_tokens
    limit = max(20, int(size * _WORDS_PER_TOKEN))
    overlap = max(0, min(int(overlap_size * _WORDS_PER_TOKEN), limit // 2))

    chunks: list[Chunk] = []
    lines: list[tuple[str, int | None]] = []
    clause: str | None = None
    section: str | None = None
    unnumbered_heading: str | None = None
    titles: dict[str, str] = {}

    def flush() -> None:
        for text, words, page, breaks in _split_clause(lines, limit, overlap):
            chunks.append(
                Chunk(
                    len(chunks),
                    text,
                    round(words / _WORDS_PER_TOKEN),
                    page,
                    section,
                    clause,
                    breaks,
                )
            )
        lines.clear()

    for block in blocks:
        if lines and block.page != lines[-1][1]:
            previous = lines[-1][1]
            if clause is None or previous is None or block.page != previous + 1:
                flush()
        for raw in block.text.splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            numbered = None if block.table else _NUMBERED_LINE.match(line)
            subclause = _SUBCLAUSE.match(line) if clause and not block.table else None
            if numbered:
                number = _clause_number(numbered["number"])
                title = _title(numbered["body"])
                if (
                    numbered["label"]
                    or "." in number
                    or "(" in number
                    or title
                    or numbered["separator"].strip()
                ):
                    flush()
                    clause = number
                    if title or block.heading:
                        suffix = title or numbered["body"]
                        titles[number] = f"{number}. {suffix}".rstrip(". ")[:200]
                    section = next(
                        (
                            titles[parent]
                            for parent in reversed(titles)
                            if number == parent or number.startswith((f"{parent}.", f"{parent}("))
                        ),
                        unnumbered_heading,
                    )
            elif subclause:
                flush()
                assert clause is not None
                clause = clause.split("(")[0] + subclause[1].lower()
            elif not block.table and (
                block.heading
                or (
                    line.isupper()
                    and any(c.isalpha() for c in line)
                    and not line.endswith((".", "!", "?"))
                    and len(line.split()) <= 10
                    and not re.fullmatch(r"PAGE \d+", line)
                )
            ):
                flush()
                section = line[:200]
                unnumbered_heading = section
                titles.clear()
                clause = None
            lines.append((line, block.page))

    flush()
    return chunks
