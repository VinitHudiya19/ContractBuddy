"""Translate clause analysis results into contract columns."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contract import Contract, ContractVersion
from app.models.enums import ContractStatus

# Columns that live as JSON text.
_JSON_FIELDS = (
    "missing_clauses",
    "obligations",
    "parties",
    "auto_tags",
    "action_items",
    "compliance_flags",
)
# Plain columns an analysis run is allowed to write.
_SCALAR_FIELDS = (
    "analysis_source",
    "contract_number",
    "owner",
    "department",
    "vendor",
    "client",
    "value",
    "currency",
    "effective_date",
    "expiry_date",
    "renewal_date",
    "priority",
    "health_score",
    "risk_score",
    "payment_terms",
)


def _analysis_columns(analysis: dict[str, Any]) -> dict[str, Any]:
    columns = {field: analysis[field] for field in _SCALAR_FIELDS if field in analysis}
    for field in _JSON_FIELDS:
        value = analysis.get(field)
        if value is not None:
            columns[field] = json.dumps(value if isinstance(value, (list, dict)) else [str(value)])
    return columns


class ContractRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    def create_contract(
        self,
        *,
        title: str,
        filename: str,
        organization_id: UUID,
        file_path: str,
        document_id: UUID | None,
        analysis: dict[str, Any],
    ) -> Contract:
        contract = Contract(
            title=title,
            filename=filename,
            status=ContractStatus.ai_processed,
            organization_id=organization_id,
            versions=[ContractVersion(file_path=file_path, document_id=document_id)],
            **_analysis_columns(analysis),
        )
        self.db.add(contract)
        return contract

    async def update_analysis(self, contract: Contract, analysis: dict[str, Any]) -> Contract:
        for field, value in _analysis_columns(analysis).items():
            setattr(contract, field, value)
        contract.status = ContractStatus.ai_processed
        await self.db.commit()
        await self.db.refresh(contract)
        return contract
