import re

from app.services.chunking import clause_references

_WORD = re.compile(r"[a-z0-9]{3,}")
_SENTENCE = re.compile(
    r"(?<!\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.)(?<!\bSept\.)"
    r"(?<=[.!?])\s+",
    re.I,
)
_STOPWORDS = set(
    "what when where who which how does this that the are was were can shall contract agreement "
    "about with from have has term terms clause they their any there "
    "summarize summary explain find identify contain mention include section article "
    "say state".split()
)


def source_sentences(text: str) -> list[str]:
    parts = text.splitlines() if "|" in text else _SENTENCE.split(text)
    return [" ".join(part.split()) for part in parts]


def select_excerpts(question: str, sources: list[dict[str, str]]) -> list[tuple[str, str]]:
    terms = set(_WORD.findall(question.lower())) - _STOPWORDS
    overview = any(word in question.lower() for word in ("summarize", "summary", "overview"))
    clause_only = bool(clause_references(question)) and not any(term.isalpha() for term in terms)
    matches: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for source in sources:
        text = source["text"]
        heading = source.get("section", "").lower().rstrip(".: ")
        title = re.sub(r"^\d[\w.()]*\s+", "", heading)
        heading_words = set(_WORD.findall(heading))
        for sentence in source_sentences(text):
            if len(sentence) > 600:
                sentence = sentence[:601].rsplit(" ", 1)[0][:600]
            if len(sentence) < 12 or sentence in seen:
                continue
            if sentence.lower().rstrip(".: ") in (heading, title):
                continue
            if (
                sentence.isupper()
                and not sentence.endswith((".", "!", "?"))
                and "|" not in sentence
            ):
                continue
            words = set(_WORD.findall(sentence.lower()))
            score = sum(
                2
                if term in words
                else any(len(term) >= 4 and word.startswith(term[:4]) for word in words)
                for term in terms
            )
            if not score and terms & heading_words:
                score = 1
            if score or overview or clause_only:
                matches.append((score, sentence, source["marker"]))
                seen.add(sentence)
    matches.sort(key=lambda match: match[0], reverse=True)
    return [(marker, sentence) for _, sentence, marker in matches[:4]]
