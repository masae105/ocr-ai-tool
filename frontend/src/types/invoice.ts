export interface InvoiceDetailSchema {
  product_name: string;
  amount: number;
}

export interface AiResultSchema {
  status: string;
  severity: string;
  issues: string[];
  recommendation: string;
}

export interface InvoiceRecordSchema {
  id: number | null;
  filename: string;
  company_name: string;
  invoice_date: string;
  total_amount: number;
  amount_check: string;
  document_type: string;
  extraction_method: "rule" | "gemini_fallback" | "ai_only";
  details: InvoiceDetailSchema[];
  ai_result: AiResultSchema;
  issuer_name?: string | null;
  document_date?: string | null;
  tax_rate_breakdown?: string;
  invoice_number?: string | null;
  suggested_account_title?: string | null;
  account_reason?: string;
  possible_duplicate?: boolean;
  duplicate_ids?: number[];
  needs_review?: boolean;
}

export interface DocumentListResponse {
  documents: InvoiceRecordSchema[];
  count: number;
  total_amount: number;
}

export interface ValidateResponse {
  is_ok: boolean;
  amount_check: string;
  errors: string[];
}
