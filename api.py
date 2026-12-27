import base64
import binascii
import os
import logging
import mimetypes
import secrets
import shutil
import sys
import tempfile
import time
import unicodedata
from io import BytesIO
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import AsyncIterator, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
from starlette.datastructures import Headers
from starlette.routing import Match, get_route_path
from starlette.types import ASGIApp, Receive, Scope, Send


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
from original_storage import OriginalStorage
from validator import check_total_amount
from schemas import (
    AiResultSchema,
    DocumentListResponse,
    InvoiceDetailSchema,
    InvoiceRecordSchema,
    ValidateResponse,
)


logger = logging.getLogger(__name__)

MAX_IMAGE_SIDE = 1600
JPEG_QUALITY = 85

register_heif_opener()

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
    username_set = bool(os.environ.get("BASIC_AUTH_USERNAME"))
    password_set = bool(os.environ.get("BASIC_AUTH_PASSWORD"))
    if not username_set and not password_set:
        logger.warning("Basic認証は無効です。ユーザー名とパスワードが未設定または空です。")
    elif username_set != password_set:
        logger.warning("Basic認証の設定が片方のみのため、認証は無効です。")
    OriginalStorage(UPLOADS_DIR)
    init_db()
    init_document_db()
    yield


class _BasicAuthMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "GET" and get_route_path(scope) == "/api/health":
            await self.app(scope, receive, send)
            return

        username = os.environ.get("BASIC_AUTH_USERNAME", "")
        password = os.environ.get("BASIC_AUTH_PASSWORD", "")
        if not username or not password:
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).get("authorization", "")
        scheme, _, encoded = authorization.partition(" ")
        valid = False
        if scheme.lower() == "basic" and encoded:
            try:
                decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
                supplied_username, separator, supplied_password = decoded.partition(":")
                if separator:
                    username_matches = secrets.compare_digest(
                        supplied_username.encode("utf-8"), username.encode("utf-8")
                    )
                    password_matches = secrets.compare_digest(
                        supplied_password.encode("utf-8"), password.encode("utf-8")
                    )
                    valid = username_matches and password_matches
            except (binascii.Error, ValueError, UnicodeDecodeError):
                pass

        if not valid:
            response = PlainTextResponse(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="ocr-ai-tool"'},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


app = FastAPI(title="Invoice API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(_BasicAuthMiddleware)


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


def _normalize_image_file(
    file_path: str,
    filename: str,
    content_type: str | None,
) -> tuple[str, str | None]:
    suffix = Path(filename).suffix.lower()
    guessed_type = mimetypes.guess_type(filename)[0]
    if suffix == ".pdf" or not (
        (content_type or "").lower().startswith("image/")
        or (guessed_type or "").startswith("image/")
        or suffix in {".heic", ".heif"}
    ):
        return file_path, content_type

    try:
        with Image.open(file_path) as image:
            with ImageOps.exif_transpose(image) as oriented:
                with oriented.convert("RGB") as rgb_image:
                    rgb_image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
                    output = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
                    normalized_path = output.name
                    try:
                        with output:
                            rgb_image.save(output, format="JPEG", quality=JPEG_QUALITY)
                    except BaseException:
                        os.unlink(normalized_path)
                        raise
    except UnidentifiedImageError as exc:
        raise ValueError("画像ファイルを読み込めませんでした。") from exc
    return normalized_path, "image/jpeg"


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
    normalized_path = None
    stored_reference = None
    document_saved = False
    filename = file.filename or "upload"
    storage = OriginalStorage(UPLOADS_DIR)

    try:
        with tempfile.NamedTemporaryFile(
            suffix=Path(filename).suffix,
            delete=False,
        ) as temp_file:
            temp_path = temp_file.name
            shutil.copyfileobj(file.file, temp_file)

        normalized_path, normalized_type = _normalize_image_file(
            temp_path, filename, file.content_type
        )
        record = _analyze_invoice_path(
            normalized_path,
            filename,
            normalized_type,
            analysis_mode,
        )
        suffix = Path(filename).suffix.lower()
        guessed_type = mimetypes.guess_type(filename)[0] or ""
        if (
            suffix not in {".pdf", ".heic", ".heif"}
            and not guessed_type.startswith("image/")
        ):
            suffix = (
                mimetypes.guess_extension(
                    (file.content_type or "").split(";", 1)[0].strip().lower()
                )
                if normalized_path != temp_path
                else None
            ) or ".bin"
        stored_reference = storage.new_reference(suffix)
        storage.save(temp_path, stored_reference)
        document_id, duplicate_ids = create_document(
            record.model_dump(),
            stored_reference,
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
            try:
                if normalized_path is not None and normalized_path != temp_path:
                    os.unlink(normalized_path)
            finally:
                if temp_path is not None:
                    os.unlink(temp_path)
        finally:
            if not document_saved and stored_reference is not None:
                storage.delete(stored_reference)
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


class _TemporaryFileResponse(FileResponse):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            Path(self.path).unlink(missing_ok=True)


@app.get("/api/documents/{document_id}/file")
def get_document_file(document_id: int) -> FileResponse:
    source = get_document_source(document_id)
    if not source:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")

    try:
        path, temporary = OriginalStorage(UPLOADS_DIR).materialize(source["file_path"])
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="原本ファイルが見つかりません。") from exc

    response_type = _TemporaryFileResponse if temporary else FileResponse
    return response_type(path, filename=source["filename"])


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

    try:
        path, temporary = OriginalStorage(UPLOADS_DIR).materialize(source["file_path"])
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="原本ファイルが見つかりません。") from exc

    normalized_path = None
    try:
        normalized_path, normalized_type = _normalize_image_file(
            str(path),
            source["filename"],
            mimetypes.guess_type(source["filename"])[0]
            or mimetypes.guess_type(path.name)[0],
        )
        record = _analyze_invoice_path(
            normalized_path,
            source["filename"],
            normalized_type,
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
        try:
            if normalized_path is not None and normalized_path != str(path):
                os.unlink(normalized_path)
        finally:
            try:
                if temporary:
                    path.unlink(missing_ok=True)
            finally:
                logger.info(
                    "全体: %.2f秒 (operation=reanalyze, filename=%s)",
                    time.perf_counter() - request_started_at,
                    source["filename"],
                )


@app.delete("/api/documents/{document_id}", status_code=204)
def remove_saved_document(document_id: int) -> Response:
    source = get_document_source(document_id)
    if not source:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")

    if source["file_path"]:
        OriginalStorage(UPLOADS_DIR).delete(source["file_path"])
    deleted, stored_path = delete_document(document_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="書類が見つかりません。")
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


class _FrontendRoute(APIRoute):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http":
            path = get_route_path(scope)
            if path == "/api" or path.startswith("/api/") or path == "/healthz":
                return Match.NONE, {}
        return super().matches(scope)


def _mount_frontend(application: FastAPI, dist_dir: Path) -> None:
    if not dist_dir.is_dir():
        return

    dist_dir = dist_dir.resolve()
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    def frontend(path: str) -> FileResponse:
        if path == "assets" or path.startswith("assets/"):
            raise HTTPException(status_code=404)
        requested = (dist_dir / path).resolve()
        if not requested.is_relative_to(dist_dir):
            raise HTTPException(status_code=404)
        return FileResponse(requested if requested.is_file() else dist_dir / "index.html")

    application.router.add_api_route(
        "/{path:path}",
        frontend,
        methods=["GET"],
        include_in_schema=False,
        route_class_override=_FrontendRoute,
    )


_mount_frontend(app, PROJECT_ROOT / "frontend" / "dist")
