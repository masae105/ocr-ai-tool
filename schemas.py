from typing import Literal

from pydantic import BaseModel, Field


class InvoiceDetailSchema(BaseModel):
    product_name: str
    amount: int


class AiResultSchema(BaseModel):
    status: str
    severity: str
    issues: list[str]
    recommendation: str


class InvoiceRecordSchema(BaseModel):
    id: int | None = None
    filename: str
    company_name: str
    invoice_date: str
    total_amount: int
    amount_check: str
    document_type: str
    extraction_method: Literal["rule", "gemini_fallback", "ai_only"] = "rule"
    details: list[InvoiceDetailSchema]
    ai_result: AiResultSchema
    issuer_name: str | None = None
    document_date: str | None = None
    tax_rate_breakdown: str = ""
    invoice_number: str | None = None
    suggested_account_title: str | None = None
    account_reason: str = ""
    possible_duplicate: bool = False
    duplicate_ids: list[int] = Field(default_factory=list)
    needs_review: bool = False


class ValidateResponse(BaseModel):
    is_ok: bool
    amount_check: str
    errors: list[str]


class DocumentListResponse(BaseModel):
    documents: list[InvoiceRecordSchema]
    count: int
    total_amount: int
