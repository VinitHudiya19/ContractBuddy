from __future__ import annotations

import json
import re
from typing import Any

from app.core.logging import get_logger
from app.providers.factory import get_llm
from app.providers.llm.messages import document_messages

logger = get_logger(__name__)

_MAX_CHARS = 12_000

# Clauses a commercial agreement is normally expected to contain. Absence is
# what drives both the "missing clauses" list and the risk score.
_EXPECTED_CLAUSES: dict[str, tuple[str, ...]] = {
    "Termination": ("terminat",),
    "Limitation of Liability": ("liabilit", "indemnif"),
    "Confidentiality": ("confidential", "non-disclosure", "nondisclosure"),
    "Governing Law": ("governing law", "jurisdiction", "governed by"),
    "Payment Terms": ("payment", "invoice", "fees"),
    "Dispute Resolution": ("dispute", "arbitrat", "mediation"),
    "Data Protection": ("gdpr", "data protection", "personal data", "privacy"),
    "Intellectual Property": ("intellectual property", "ownership", "copyright"),
    "Service Levels": ("service level", "sla", "uptime", "availability"),
    "Force Majeure": ("force majeure",),
}

_FIELD_LIMITS = {
    "contract_number": 50,
    "owner": 120,
    "department": 100,
    "vendor": 150,
    "client": 150,
    "currency": 10,
    "effective_date": 30,
    "expiry_date": 30,
    "renewal_date": 30,
    "payment_terms": 300,
}
_LIST_LIMITS = {"parties": 6, "obligations": 8}
_PROMPT = (
    "Extract contract details from document_text as a JSON object. "
    f"String fields: {', '.join(_FIELD_LIMITS)}. "
    "The parties and obligations fields are arrays of strings. "
    "Copy exact phrases from the document. Omit missing values. Return only the JSON object."
)


def _supported_fields(raw: str, excerpt: str) -> dict[str, Any]:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return {}

    text = " ".join(excerpt.split()).casefold()
    fields: dict[str, Any] = {}

    def supported(value: object, limit: int) -> str | None:
        if not isinstance(value, str):
            return None
        phrase = " ".join(value.split())
        if phrase and len(phrase) <= limit and phrase.casefold() in text:
            return phrase
        return None

    for field, limit in _FIELD_LIMITS.items():
        value = supported(parsed.get(field), limit)
        if value is not None:
            fields[field] = value

    for field, limit in _LIST_LIMITS.items():
        values = parsed.get(field)
        if isinstance(values, list):
            matches = dict.fromkeys(phrase for value in values if (phrase := supported(value, 300)))
            if matches:
                fields[field] = list(matches)[:limit]

    return fields


async def analyze_contract(title: str, text: str = "") -> dict[str, Any]:
    body = text.strip()
    analysis = _rule_based(title, body)
    if not body:
        return analysis

    llm = get_llm()
    if llm is None:
        return analysis

    excerpt = body[:_MAX_CHARS]
    try:
        result = await llm.generate(
            document_messages(_PROMPT, document_text=excerpt),
            temperature=0.0,
            max_tokens=1500,
        )
        verified = _supported_fields(result, excerpt)
    except Exception as exc:
        logger.warning("contract analysis used rules", extra={"error_type": type(exc).__name__})
        return analysis

    if verified:
        analysis.update(verified)
        analysis["analysis_source"] = "llm"
    return analysis


def _rule_based(title: str, text: str) -> dict[str, Any]:
    lowered = text.lower()

    present: list[str] = []
    missing: list[str] = []
    for clause, keywords in _EXPECTED_CLAUSES.items():
        (present if any(k in lowered for k in keywords) else missing).append(clause)

    coverage = len(present) / len(_EXPECTED_CLAUSES) if text else 0.0
    health = int(round(coverage * 100))
    risk = 100 - health

    return {
        "analysis_source": "rules",
        "contract_number": _first(
            text, r"\b(?:contract|agreement)\s*(?:no\.?|number|#)\s*[:\-]?\s*([A-Z0-9\-/]{3,})"
        ),
        "owner": None,
        "department": None,
        # Case-sensitive on purpose: the leading [A-Z] is what anchors the match
        # to the start of a proper noun rather than mid-sentence.
        "vendor": _first(
            text,
            r'([A-Z][A-Za-z0-9&.,\- ]{2,60}?)\s*\(\s*"?(?:Vendor|Supplier|Provider)"?\s*\)',
            flags=0,
        ),
        "client": _first(
            text,
            r'([A-Z][A-Za-z0-9&.,\- ]{2,60}?)\s*\(\s*"?(?:Client|Customer|Buyer)"?\s*\)',
            flags=0,
        ),
        "value": _money(text),
        "currency": "USD" if ("usd" in lowered or "$" in text) else None,
        "effective_date": _first(
            text,
            r"effective\s+(?:date\s+)?(?:as\s+of\s+)?"
            r"([A-Z][a-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})",
        ),
        "expiry_date": _first(
            text,
            r"(?:expir\w*|terminat\w*|end)\s+(?:on|date)?\s*"
            r"([A-Z][a-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})",
        ),
        "renewal_date": None,
        "priority": "High" if risk >= 50 else "Medium" if risk >= 25 else "Low",
        "health_score": health,
        "risk_score": risk,
        "missing_clauses": missing,
        "obligations": _obligations(text),
        "payment_terms": _first(text, r"((?:net\s*\d{1,3}|within\s+\d{1,3}\s+days)[^.\n]{0,120})"),
        "parties": _parties(text),
        "auto_tags": _tags(title, lowered),
        "action_items": [f"Add a {clause} clause" for clause in missing[:5]],
        "compliance_flags": [f"{clause} clause present" for clause in present],
    }


def _first(text: str, pattern: str, flags: int = re.IGNORECASE) -> str | None:
    match = re.search(pattern, text, flags=flags)
    if not match:
        return None
    return re.sub(r"^(?:and|between|with|by)\s+", "", match.group(1).strip(), flags=re.I)


def _money(text: str) -> float | None:
    """Largest currency amount in the document, usually the contract value."""
    amounts = []
    for raw in re.findall(r"(?:USD|\$)\s*([\d,]+(?:\.\d{1,2})?)", text, flags=re.IGNORECASE):
        try:
            amounts.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return max(amounts) if amounts else None


def _obligations(text: str) -> list[str]:
    """Sentences carrying an obligation verb ("shall", "must", "agrees to")."""
    found = []
    for sentence in re.split(r"(?<=[.;])\s+", text):
        clean = " ".join(sentence.split())
        if 25 < len(clean) < 300 and re.search(
            r"\b(shall|must|agrees to|is required to|will provide|undertakes to)\b",
            clean,
            flags=re.IGNORECASE,
        ):
            found.append(clean)
    return found[:8]


def _parties(text: str) -> list[str]:
    """Named entities followed by a defined role, e.g. `Acme Corp ("Client")`."""
    matches = re.findall(r'([A-Z][A-Za-z0-9&.,\- ]{2,60}?)\s*\(\s*"?([A-Za-z ]{3,20})"?\s*\)', text)
    seen, parties = set(), []
    for name, role in matches:
        entry = f"{name.strip()} ({role.strip().title()})"
        if entry.lower() not in seen:
            seen.add(entry.lower())
            parties.append(entry)
    return parties[:6]


def _tags(title: str, lowered: str) -> list[str]:
    haystack = f"{title.lower()} {lowered}"
    tags = [
        tag
        for tag, keywords in {
            "NDA": ("non-disclosure", "nda", "confidentiality agreement"),
            "SaaS": ("saas", "software as a service", "subscription"),
            "MSA": ("master service", "master agreement", "msa"),
            "SLA": ("service level", "sla", "uptime"),
            "Employment": ("employment", "employee", "salary"),
            "Lease": ("lease", "premises", "landlord"),
        }.items()
        if any(k in haystack for k in keywords)
    ]
    return tags or ["General Agreement"]
