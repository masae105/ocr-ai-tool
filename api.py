import os
import logging
import mimetypes
import shutil
import sys
import tempfile
import time
import unicodedata
import uuid
from io import BytesIO
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import AsyncIterator, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill


PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

SRC_DIR = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from main import process_invoice
from database import init_db
from ai_config import get_provider_name
from ai_gemini_provider import GeminiProvider
from ai_service import AIService
from document_db import (
    UPLOADS_DIR,
    create_document,
    delete_document,
    get_document_source,
    init_document_db,
    list_documents,
    update_document,
)
from validator import check_total_amount
from schemas import (
    AiResultSchema,
    DocumentListResponse,
    InvoiceDetailSchema,
    InvoiceRecordSchema,
    ValidateResponse,
)


logger = logging.getLogger(__name__)

DOCUMENT_TYPE_LABELS = {
    "invoice": "請求書",
    "receipt": "レシート",
    "ryoshusho": "領収書",
    "other": "その他",
}


def _excel_display_width(value: object) -> int:
    return sum(
        2 if unicodedata.east_asian_width(character) in {"F", "W"} else 1
        for character in str(value)
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_db()
    init_document_db()
    yield


app = FastAPI(title="Invoice API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _gemini_fallback_reasons(data: dict) -> list[str]:
    document_type = str(data.get("書類タイプ", "")).upper()
    details = data.get("明細") or []
    amount_check = str(data.get("金額チェック", "")).strip().upper()
    required_fields_missing = (
        not data.get("会社名")
        or not data.get("請求日")
        or not data.get("合計金額")
    )
    reasons = []
    if "UNKNOWN" in document_type:
        reasons.append("unknown_layout")
    if not details:
        reasons.append("no_details")
    if required_fields_missing:
        reasons.append("missing_required_fields")
    if amount_check == "NG":
        reasons.append("amount_check_ng")
    return reasons


def _merge_gemini_extraction(data: dict, extraction: dict) -> dict:
    issuer_name = extraction.get("issuer_name") or extraction.get("company_name")
    document_date = extraction.get("document_date") or extraction.get("invoice_date")
    if issuer_name:
        data["会社名"] = issuer_name
    if document_date:
        data["請求日"] = document_date
    if extraction.get("total_amount") is not None:
        data["合計金額"] = extraction["total_amount"]

    items = extraction.get("items") or []
    if items:
        data["明細"] = [
            {"商品名": item["name"], "金額": item["amount"]}
            for item in items
        ]

    layout_type = extraction.get("layout_type") or "ai_detected"
    document_type = extraction.get("document_type", "invoice")
    document_label = DOCUMENT_TYPE_LABELS.get(document_type, "その他")
    data["書類タイプ"] = f"{document_label}（Layout {layout_type}）"
    return check_total_amount(data)


def _fallback_ai_result() -> dict:
    return {
        "status": "warning",
        "severity": "medium",
        "issues": [
            "AI解析を実行できませんでした。しばらくしてから再度お試しください。"
        ],
        "recommendation": (
            "請求書の抽出結果は表示されています。"
            "内容は原本と照合してご確認ください。"
        ),
    }


def _validate_transaction_date(value: str | None) -> None:
    if not value:
        return
    try:
        parsed_date = date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="取引日はYYYY-MM-DD形式で指定してください。",
        ) from exc
    if parsed_date.isoformat() != value:
        raise HTTPException(
            status_code=422,
            detail="取引日はYYYY-MM-DD形式で指定してください。",
        )


def _analyze_invoice_path(
    file_path: str,
    filename: str,
    mime_type: str | None,
    analysis_mode: Literal["hybrid", "ai_only"] = "hybrid",
) -> InvoiceRecordSchema:
    ocr_started_at = time.perf_counter()
    if analysis_mode == "ai_only":
        data = {}
        logger.info("OCR: 0.00秒 (analysis_mode=ai_only, skipped)")
    else:
        try:
            data = process_invoice(file_path, include_ai_analysis=False)
        except ValueError as exc:
            logger.warning(
                "ルールベース抽出に失敗したためGemini画像抽出を試行します: %s",
                exc,
            )
            data = {}
        finally:
            logger.info(
                "OCR: %.2f秒 (analysis_mode=%s, filename=%s)",
                time.perf_counter() - ocr_started_at,
                analysis_mode,
                filename,
            )

    extraction_method = "ai_only" if analysis_mode == "ai_only" else "rule"
    extraction = {}
    needs_review = False
    document_type = "invoice"
    fallback_reasons = _gemini_fallback_reasons(data)
    if fallback_reasons:
        logger.info(
            "Gemini画像フォールバックを開始します: reasons=%s",
            ",".join(fallback_reasons),
        )
    else:
        logger.info("Gemini画像分類と確定申告向け項目の抽出を開始します")

    gemini_started_at = time.perf_counter()
    try:
        extraction = GeminiProvider().extract_invoice_from_image(
            file_path=file_path,
            mime_type=mime_type,
        )
    except Exception as exc:
        logger.exception(
            "Gemini画像抽出に失敗しました。ルール抽出結果を返します: %s",
            exc,
        )
        if not data:
            raise HTTPException(
                status_code=502,
                detail="ルール抽出とGemini画像抽出の両方に失敗しました。",
            ) from exc
        needs_review = True
    else:
        document_type = extraction.get("document_type", "invoice")
        if analysis_mode == "ai_only" or fallback_reasons or document_type != "invoice":
            extraction_method = (
                "ai_only" if analysis_mode == "ai_only" else "gemini_fallback"
            )
            logger.info(
                "Gemini画像抽出に成功しました: extraction_method=%s",
                extraction_method,
            )
            data = _merge_gemini_extraction(data, extraction)
    finally:
        logger.info(
            "Gemini画像処理: %.2f秒 (operation=image_extraction, filename=%s)",
            time.perf_counter() - gemini_started_at,
            filename,
        )

    if analysis_mode == "ai_only" or get_provider_name() == "gemini":
        ai_result = extraction.get("ai_result") or _fallback_ai_result()
    else:
        ai_result = AIService().analyze(data)
    data["ai_result"] = ai_result
    details = [
        InvoiceDetailSchema(
            product_name=item.get("商品名", ""),
            amount=item.get("金額", 0),
        )
        for item in data.get("明細", [])
    ]

    record = InvoiceRecordSchema(
        filename=filename,
        company_name=data.get("会社名") or "",
        invoice_date=data.get("請求日") or "",
        total_amount=data.get("合計金額", 0),
        amount_check=data.get("金額チェック") or "",
        document_type=document_type,
        extraction_method=extraction_method,
        details=details,
        ai_result=AiResultSchema(
            status=ai_result.get("status", ""),
            severity=ai_result.get("severity", ""),
            issues=ai_result.get("issues", []),
            recommendation=ai_result.get("recommendation", ""),
        ),
        issuer_name=data.get("会社名") or "",
        document_date=data.get("請求日") or "",
        tax_rate_breakdown=extraction.get("tax_rate_breakdown", ""),
        invoice_number=extraction.get("invoice_number"),
        suggested_account_title=extraction.get("suggested_account_title"),
        account_reason=extraction.get("account_reason", ""),
        needs_review=needs_review,
    )
    _validate_transaction_date(record.document_date or record.invoice_date)
    return record


@app.post("/api/invoices/analyze", response_model=InvoiceRecordSchema)
def analyze_invoice(
    file: UploadFile = File(...),
    analysis_mode: Literal["hybrid", "ai_only"] = Form("hybrid"),
) -> InvoiceRecordSchema:
    request_started_at = time.perf_counter()
    temp_path = None
    stored_upload_path = None
    document_saved = False
    filename = file.filename or "upload"

    try:
        with tempfile.NamedTemporaryFile(
            suffix=Path(filename).suffix,
            delete=False,
        ) as temp_file:
            temp_path = temp_file.name
            shutil.copyfileobj(file.file, temp_file)

        record = _analyze_invoice_path(
            temp_path,
            filename,
            file.content_type,
            analysis_mode,
        )
        suffix = Path(filename).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".pdf"}:
            suffix = ".bin"
        stored_upload_path = UPLOADS_DIR / f"{uuid.uuid4().hex}{suffix}"
        shutil.copyfile(temp_path, stored_upload_path)
        document_id, duplicate_ids = create_document(
            record.model_dump(),
            str(stored_upload_path),
        )
        document_saved = True
        return record.model_copy(
            update={
                "id": document_id,
                "possible_duplicate": bool(duplicate_ids),
                "duplicate_ids": duplicate_ids,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        try:
            if temp_path is not None:
                os.unlink(temp_path)
        finally:
            if (
                not document_saved
                and stored_upload_path is not None
                and stored_upload_path.exists()
            ):
                stored_upload_path.unlink()
            logger.info(
                "全体: %.2f秒 (filename=%s)",
                time.perf_counter() - request_started_at,
                filename,
            )


@app.get("/api/documents", response_model=DocumentListResponse)
def get_documents(
    start_date: date | None = None,
    end_date: date | None = None,
) -> DocumentListResponse:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail="開始日は終了日以前の日付を指定してください。",
        )
    records, total_amount = list_documents(
        start_date.isoformat() if start_date else None,
        end_date.isoformat() if end_date else None,
    )
    return DocumentListResponse(
        documents=records,
        count=len(records),
        total_amount=total_amount,
    )


@app.get("/api/documents/{document_id}/file")
def get_document_file(document_id: int) -> FileResponse:
    source = get_document_source(document_id)
    if not source:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")

    path = Path(source["file_path"]).resolve()
    if path.parent != UPLOADS_DIR.resolve() or not path.is_file():
        raise HTTPException(status_code=404, detail="原本ファイルが見つかりません。")

    return FileResponse(path, filename=source["filename"])


@app.put("/api/documents/{document_id}", response_model=InvoiceRecordSchema)
def update_saved_document(
    document_id: int,
    record: InvoiceRecordSchema,
) -> InvoiceRecordSchema:
    _validate_transaction_date(record.document_date or record.invoice_date)
    updated, duplicate_ids = update_document(document_id, record.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")
    return record.model_copy(
        update={
            "id": document_id,
            "possible_duplicate": bool(duplicate_ids),
            "duplicate_ids": duplicate_ids,
            "needs_review": False,
        }
    )


@app.post(
    "/api/documents/{document_id}/reanalyze",
    response_model=InvoiceRecordSchema,
)
def reanalyze_saved_document(document_id: int) -> InvoiceRecordSchema:
    request_started_at = time.perf_counter()
    source = get_document_source(document_id)
    if not source:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")

    path = Path(source["file_path"]).resolve()
    if path.parent != UPLOADS_DIR.resolve() or not path.is_file():
        raise HTTPException(status_code=404, detail="原本ファイルが見つかりません。")

    try:
        record = _analyze_invoice_path(
            str(path),
            source["filename"],
            mimetypes.guess_type(source["filename"])[0],
        )
        if record.needs_review:
            raise HTTPException(
                status_code=502,
                detail="Gemini解析に失敗したため、既存データは更新されませんでした。",
            )
        updated, duplicate_ids = update_document(
            document_id,
            record.model_dump(),
            needs_review=False,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="書類が見つかりません。")
        return record.model_copy(
            update={
                "id": document_id,
                "possible_duplicate": bool(duplicate_ids),
                "duplicate_ids": duplicate_ids,
                "needs_review": False,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        logger.info(
            "全体: %.2f秒 (operation=reanalyze, filename=%s)",
            time.perf_counter() - request_started_at,
            source["filename"],
        )


@app.delete("/api/documents/{document_id}", status_code=204)
def remove_saved_document(document_id: int) -> Response:
    deleted, stored_path = delete_document(document_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")

    if stored_path:
        path = Path(stored_path).resolve()
        if path.parent == UPLOADS_DIR.resolve() and path.is_file():
            path.unlink()
    return Response(status_code=204)


@app.post("/api/invoices/export.xlsx")
def export_invoices_xlsx(
    records: list[InvoiceRecordSchema],
) -> Response:
    if not records:
        raise HTTPException(status_code=422, detail="出力対象の完了書類がありません。")

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "確定申告用"
    headers = [
        "ファイル名",
        "書類種別",
        "取引日",
        "取引先・店舗名",
        "勘定科目候補",
        "インボイス登録番号",
        "税率ごとの内訳",
        "合計金額",
        "明細件数",
    ]
    worksheet.append(headers)

    document_type_labels = {
        "invoice": "請求書",
        "receipt": "レシート",
        "ryoshusho": "領収書",
        "other": "その他",
    }
    for record in records:
        values = [
            record.filename,
            document_type_labels.get(record.document_type, record.document_type),
            record.document_date or record.invoice_date,
            record.issuer_name or record.company_name,
            record.suggested_account_title or "",
            record.invoice_number or "",
            record.tax_rate_breakdown,
            record.total_amount,
            len(record.details),
        ]
        worksheet.append(values)
        for cell in worksheet[worksheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    header_fill = PatternFill(fill_type="solid", fgColor="E2F0D9")
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill

    amount_column = headers.index("合計金額") + 1
    for row in range(2, worksheet.max_row + 1):
        worksheet.cell(row=row, column=amount_column).number_format = "#,##0"

    for column in worksheet.columns:
        column_letter = column[0].column_letter
        content_width = max(_excel_display_width(cell.value or "") for cell in column)
        worksheet.column_dimensions[column_letter].width = min(content_width + 2, 255)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="tax_documents.xlsx"'},
    )


@app.post("/api/invoices/validate", response_model=ValidateResponse)
def validate_invoice(record: InvoiceRecordSchema) -> ValidateResponse:
    details_total = sum(detail.amount for detail in record.details)
    is_ok = details_total == record.total_amount
    errors = [] if is_ok else ["明細合計と請求書合計金額が一致していません"]

    return ValidateResponse(
        is_ok=is_ok,
        amount_check="OK" if is_ok else "NG",
        errors=errors,
    )
