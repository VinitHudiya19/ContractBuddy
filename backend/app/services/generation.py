import asyncio
import re

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as InvalidOutput

from app.core.config import settings
from app.core.exceptions import LLMProviderError
from app.core.logging import get_logger
from app.providers.factory import get_llm
from app.providers.llm.messages import LLMMessage, document_messages
from app.schemas.conversation import CitationPublic
from app.services.chunking import clause_references
from app.services.excerpts import select_excerpts, source_sentences
from app.services.hybrid_retrieval import RetrievedChunk

logger = get_logger(__name__)

SYSTEM_PROMPT = """Answer the question using only the supplied contract excerpts.
Return only JSON. Use this format:
{"points":[{"text":"One short claim.","evidence":{"S1":"An exact quote."}}]}
Each point must answer part of the question and include verbatim supporting text from one
or more supplied source IDs. One sentence per point. For dates, amounts, and time periods,
use the complete supporting sentence or table row verbatim as both the point and its quote.
Include exceptions and qualifications
when they change the answer. Use the given clause and page metadata only. The application
adds inline citation markers, so leave markers and source labels out of the text.
If the excerpts do not support an answer, return {"points":[]}. Label interpretations
and avoid definitive legal advice."""

INSUFFICIENT_CONTEXT = "I couldn't find enough evidence in the selected documents to answer that."
_SOURCE_MARKER = re.compile(r"(?:\[|【)\s*S\d+", re.I)
_QUANTITATIVE = re.compile(
    r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|"
    r"fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|half|quarter|"
    r"first|second|third|once|twice|immediate(?:ly)?|fortnight|"
    r"hours?|days?|weeks?|months?|years?|percent|dollars?|euros?)\b|[$€£₹]",
    re.I,
)
_QUANTITATIVE_QUESTION = re.compile(
    r"\b(?:how (?:many|much|long)|when|date|amount|deadline|notice period|duration)\b", re.I
)


def build_context(
    chunks: list[RetrievedChunk], references: list[str] | None = None,
) -> tuple[list[dict[str, str]], list[CitationPublic]]:
    required: dict[str, RetrievedChunk] = {}
    for number in references or []:
        matches = [
            chunk for chunk in chunks
            if chunk.clause_number == number
            or (chunk.clause_number or "").startswith((f"{number}.", f"{number}("))
        ]
        if not matches:
            return [], []
        chunk = next((chunk for chunk in matches if chunk.clause_number == number), matches[0])
        required[chunk.chunk_id] = chunk

    remaining = settings.context_chars
    sizes: dict[str, int] = {}
    # Give short clauses their full text before dividing the budget among longer clauses.
    for count, chunk in enumerate(sorted(required.values(), key=lambda c: len(c.content))):
        size = min(len(chunk.content), remaining // (len(required) - count))
        sizes[chunk.chunk_id] = size
        remaining -= size

    sources = []
    citations: list[CitationPublic] = []
    ordered = [*required.values(), *(chunk for chunk in chunks if chunk.chunk_id not in required)]
    for chunk in ordered:
        if chunk.chunk_id in sizes:
            content = chunk.content[:sizes[chunk.chunk_id]]
        else:
            if citations and len(chunk.content) > remaining:
                continue
            content = chunk.content[:remaining]
            remaining -= len(content)
        if not content.strip():
            continue
        marker = f"S{len(citations) + 1}"
        source = {"marker": marker, "text": content}
        if chunk.clause_number:
            source["clause"] = chunk.clause_number
        if chunk.section:
            source["section"] = chunk.section
        if chunk.page_number is not None:
            source["page"] = str(chunk.page_number)
            pages = [page for offset, page in chunk.page_breaks or [] if offset < len(content)]
            if pages:
                source["page"] += f"–{pages[-1]}"
        sources.append(source)
        citations.append(
            CitationPublic(
                marker=marker,
                document_id=chunk.document_id,
                chunk_id=chunk.chunk_id,
                filename=chunk.filename,
                page=chunk.page_number,
                section=chunk.section,
                clause_number=chunk.clause_number,
                snippet=content,
            )
        )
    return sources, citations


def build_messages(question: str, sources: list[dict[str, str]]) -> list[LLMMessage]:
    return document_messages(SYSTEM_PROMPT, question=question, sources=sources)


class AnswerPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=800, pattern=r"^[^\r\n]+$")
    evidence: dict[str, str] = Field(min_length=1, max_length=3)


class HostedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    points: list[AnswerPoint] = Field(max_length=6)


def _quote_citation(
    quote: str, citation: CitationPublic, chunk: RetrievedChunk
) -> CitationPublic | None:
    text = citation.snippet
    quote = " ".join(quote.split())
    if not 12 <= len(quote) <= 600:
        return None
    begin = " ".join(text.split()).find(quote)
    if begin < 0:
        return None

    first_page = last_page = citation.page
    for offset, page in chunk.page_breaks or []:
        if offset >= len(text):
            break
        # The stored offset is in the original passage. Quotes use normalized spacing.
        boundary = len(" ".join(text[:offset].split())) + 1
        if boundary <= begin:
            first_page = page
        if boundary < begin + len(quote):
            last_page = page
    return citation.model_copy(
        update={
            "snippet": quote,
            "page": first_page,
            "page_end": last_page if last_page != first_page else None,
        }
    )


def _render_points(
    points: list[AnswerPoint], citations: list[CitationPublic], chunks: list[RetrievedChunk],
    *, require_verbatim: bool = False,
) -> tuple[str, list[dict]] | None:
    if not points:
        return INSUFFICIENT_CONTEXT, []

    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    sources = {citation.marker: citation for citation in citations}
    used: dict[tuple[str, str], CitationPublic] = {}
    lines = []
    for point in points:
        if _SOURCE_MARKER.search(point.text):
            return None
        markers = []
        exact = False
        check_verbatim = require_verbatim or bool(_QUANTITATIVE.search(point.text))
        claim = " ".join(point.text.strip("“”").split())
        for source_id, quote in point.evidence.items():
            citation = sources.get(source_id)
            if citation is None or citation.chunk_id is None:
                return None
            chunk = chunks_by_id[citation.chunk_id]
            cited = _quote_citation(quote, citation, chunk)
            if cited is None:
                return None
            if check_verbatim and claim == cited.snippet:
                exact |= claim in source_sentences(chunk.content)
            key = (source_id, cited.snippet)
            if key not in used:
                used[key] = cited.model_copy(update={"marker": f"S{len(used) + 1}"})
            markers.append(f"[{used[key].marker}]")
        if check_verbatim and not exact:
            return None
        lines.append(f"{point.text} {' '.join(markers)}")
    return "\n\n".join(lines), [citation.model_dump() for citation in used.values()]


async def answer_question(question: str, chunks: list[RetrievedChunk]) -> tuple[str, list[dict]]:
    sources, citations = build_context(chunks, clause_references(question))
    if not sources:
        return INSUFFICIENT_CONTEXT, []
    provider = get_llm()
    require_verbatim = bool(_QUANTITATIVE_QUESTION.search(question))
    notice = ""
    if provider is not None:
        notice = "AI generation is unavailable."
        try:
            async with asyncio.timeout(settings.llm_timeout_seconds):
                raw = await provider.generate(build_messages(question, sources), max_tokens=1800)
        except (LLMProviderError, TimeoutError) as exc:
            logger.warning("answer provider unavailable", extra={"error_type": type(exc).__name__})
        else:
            notice = "The generated answer could not be verified."
            try:
                hosted = HostedAnswer.model_validate_json(raw)
            except InvalidOutput:
                pass
            else:
                verified = _render_points(
                    hosted.points, citations, chunks, require_verbatim=require_verbatim
                )
                if verified is not None:
                    return verified

    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    originals = {
        citation.marker: chunks_by_id[citation.chunk_id]
        for citation in citations
        if citation.chunk_id is not None
    }
    points = []
    for marker, quote in select_excerpts(question, sources):
        if require_verbatim or _QUANTITATIVE.search(quote):
            if quote not in source_sentences(originals[marker].content):
                continue
        points.append(AnswerPoint(text=f"“{quote}”", evidence={marker: quote}))
    if not points:
        return INSUFFICIENT_CONTEXT, []
    answer, used = _render_points(points, citations, chunks) or (INSUFFICIENT_CONTEXT, [])
    if not used:
        return answer, used
    prefix = "Passages from the contract"
    if notice:
        prefix = f"{notice}\n\n{prefix}"
    return f"{prefix}\n\n{answer}", used
