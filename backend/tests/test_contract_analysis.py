from __future__ import annotations

from app.services.contract_analysis import analyze_contract

_FULL_CONTRACT = """
MASTER SERVICES AGREEMENT
Between Stark Industries ("Client") and Wayne Logistics LLC ("Vendor").
1. PAYMENT. Client shall pay USD 250,000 within Net 45 days of invoice.
2. TERMINATION. Either party may terminate on 90 days notice.
3. CONFIDENTIALITY. Both parties shall protect confidential information.
4. LIABILITY. Vendor liability is limited to fees paid.
5. GOVERNING LAW. Governed by the laws of New York.
6. DISPUTE RESOLUTION. Disputes resolved by binding arbitration.
7. DATA PROTECTION. Parties comply with GDPR for personal data.
8. INTELLECTUAL PROPERTY. Ownership of deliverables transfers on payment.
9. SERVICE LEVELS. Vendor guarantees 99.9% uptime.
10. FORCE MAJEURE. Neither party is liable for events beyond its control.
"""

_SPARSE_CONTRACT = """
LETTER OF INTENT
Acme Ltd intends to purchase widgets from Globex.
The parties will negotiate final terms at a later date.
"""


class TestRuleBasedAnalysis:
    async def test_extracts_parties_and_value_from_the_text(self):
        result = await analyze_contract("MSA", _FULL_CONTRACT)
        assert result["analysis_source"] == "rules"
        assert result["vendor"] == "Wayne Logistics LLC"
        assert result["client"] == "Stark Industries"
        assert result["value"] == 250_000.0
        assert "Net 45" in result["payment_terms"]

    async def test_complete_contract_scores_better_than_sparse_one(self):
        full = await analyze_contract("MSA", _FULL_CONTRACT)
        sparse = await analyze_contract("LOI", _SPARSE_CONTRACT)

        assert full["health_score"] > sparse["health_score"]
        assert full["risk_score"] < sparse["risk_score"]
        assert len(full["missing_clauses"]) < len(sparse["missing_clauses"])

        assert {"Termination", "Confidentiality"} <= set(sparse["missing_clauses"])
        for result in (full, sparse):
            assert 0 <= result["health_score"] <= 100
            assert result["health_score"] + result["risk_score"] == 100

    async def test_obligations_come_from_sentences_in_the_document(self):
        result = await analyze_contract("MSA", _FULL_CONTRACT)
        assert result["obligations"]
        for obligation in result["obligations"]:
            assert obligation in " ".join(_FULL_CONTRACT.split())

    async def test_empty_text_does_not_invent_values(self):
        result = await analyze_contract("Untitled", "")
        assert result["value"] is None
        assert result["vendor"] is None
        assert result["health_score"] == 0

    async def test_tags_are_derived_from_content(self):
        nda = await analyze_contract("Mutual NDA", "This non-disclosure agreement...")
        assert "NDA" in nda["auto_tags"]


async def test_hosted_analysis_saves_only_supported_fields(monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services import contract_analysis

    output = {
        "vendor": "Wayne Logistics LLC",
        "client": "Different Company",
        "risk_score": 100,
        "value": 900,
        "obligations": [
            "Client shall pay USD 250,000 within Net 45 days of invoice.",
            "Invented obligation",
        ],
        "action_items": ["Invented review instruction"],
    }
    fake = SimpleNamespace(generate=AsyncMock(return_value=json.dumps(output)))
    monkeypatch.setattr(contract_analysis, "get_llm", lambda: fake)
    result = await analyze_contract("MSA", _FULL_CONTRACT)
    assert result["analysis_source"] == "llm"
    assert result["vendor"] == "Wayne Logistics LLC"
    assert result["client"] == "Stark Industries"
    assert result["risk_score"] == 0
    assert result["value"] == 250_000
    assert result["obligations"] == [output["obligations"][0]]
    assert result["action_items"] == []
    (messages,) = fake.generate.await_args.args
    assert messages[0].role == "system"
    assert json.loads(messages[1].content)["document_text"] == _FULL_CONTRACT.strip()
