import base64
import json
import logging
import math
import mimetypes
import os
import re
import time
from datetime import date
from pathlib import Path
from typing import Callable, Literal, TypeVar

from pydantic import BaseModel

from ai_config import get_gemini_api_key, get_gemini_fallback_model, get_gemini_model
from ai_provider import AIProvider


class _AiResultResponse(BaseModel):
    status: Literal["normal", "warning"]
    severity: Literal["low", "medium", "high"]
    issues: list[str]
    recommendation: str


class _InvoiceImageItem(BaseModel):
    name: str
    quantity: int | None = None
    unit_price: int | None = None
    amount: int


class _InvoiceImageResponse(BaseModel):
    layout_type: str
    document_type: Literal["invoice", "receipt", "ryoshusho", "other"]
    issuer_name: str
    document_date: str
    total_amount: int
    tax_rate_breakdown: str
    invoice_number: str | None
    suggested_account_title: str
    account_reason: str
    items: list[_InvoiceImageItem]
    ocr_corrections: str = ""
    ai_result: _AiResultResponse


_DATA_FIELDS = (
    "書類タイプ",
    "金額チェック",
    "合計金額",
    "消費税",
    "請求日",
)

logger = logging.getLogger(__name__)

_ResponseT = TypeVar("_ResponseT")


def _gemini_timeout_ms() -> int:
    raw = os.environ.get("GEMINI_TIMEOUT_SECONDS", "90")
    try:
        milliseconds = float(raw) * 1000
    except ValueError as exc:
        raise ValueError("GEMINI_TIMEOUT_SECONDS は正の秒数で指定してください。") from exc
    if not math.isfinite(milliseconds) or milliseconds <= 0:
        raise ValueError("GEMINI_TIMEOUT_SECONDS は正の秒数で指定してください。")
    return math.ceil(milliseconds)


def _create_with_retry(
    create: Callable[..., _ResponseT],
    *,
    model: str,
    generation_config: dict[str, int | str],
    **kwargs: object,
) -> _ResponseT:
    from google.genai._interactions_errors import InternalServerError
    from google.genai.errors import ServerError

    def create_for_model(selected_model: str) -> _ResponseT:
        config = generation_config.copy()
        if selected_model.rsplit("/", 1)[-1].startswith("gemini-2.5-"):
            config.pop("thinking_level", None)
        return create(model=selected_model, generation_config=config, **kwargs)

    for delay in (1, 2):
        try:
            return create_for_model(model)
        except (InternalServerError, ServerError) as exc:
            status = exc.status_code if isinstance(exc, InternalServerError) else exc.code
            if status not in {500, 502, 503, 504}:
                raise
            logger.warning(
                "Gemini API が一時的に利用できないため再試行します: status=%s, delay=%s秒",
                status,
                delay,
            )
            time.sleep(delay)
    try:
        return create_for_model(model)
    except (InternalServerError, ServerError) as exc:
        status = exc.status_code if isinstance(exc, InternalServerError) else exc.code
        if status != 503:
            raise
        fallback_model = get_gemini_fallback_model()
        if fallback_model == model:
            raise
        logger.warning(
            "Gemini API の503が続いたためフォールバックモデルを使用します: model=%s, fallback=%s",
            model,
            fallback_model,
        )
        return create_for_model(fallback_model)


class GeminiProvider(AIProvider):
    """Gemini APIで請求書の整合性を確認します。"""

    def analyze(self, data: dict) -> dict:
        api_key = get_gemini_api_key()
        if not api_key:
            raise ValueError("GEMINI_API_KEY が設定されていません。")

        from google import genai
        from google.genai import types

        model = get_gemini_model()
        started_at = time.perf_counter()

        analysis_data = {
            field: data[field]
            for field in _DATA_FIELDS
            if field in data
        }
        if "明細" in data:
            analysis_data["明細"] = [
                {
                    field: item[field]
                    for field in ("商品名", "金額")
                    if field in item
                }
                for item in data["明細"]
            ]

        try:
            with genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=_gemini_timeout_ms(),
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            ) as client:
                response = _create_with_retry(
                    client.interactions.create,
                    model=model,
                    input=(
                        "請求書の抽出データを確認し、金額や内容の問題を簡潔に分析してください。"
                        "渡された情報だけを使い、値を推測・創作しないでください。"
                        "問題がなければstatusはnormal、severityはlowにしてください。"
                        "問題があればstatusはwarning、severityはmediumまたはhighにしてください。"
                        "issuesとrecommendationは短い日本語にしてください。\n\n"
                        f"{json.dumps(analysis_data, ensure_ascii=False)}"
                    ),
                    generation_config={
                        "thinking_level": "minimal",
                        "max_output_tokens": 256,
                    },
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _AiResultResponse.model_json_schema(),
                    },
                )
        finally:
            logger.info(
                "Gemini API 呼び出し: %.2f秒 (operation=analyze, model=%s)",
                time.perf_counter() - started_at,
                model,
            )

        output_text = response.output_text
        if not isinstance(output_text, str) or not output_text.strip():
            raise ValueError("Gemini APIから解析結果が返されませんでした。")

        result = _AiResultResponse.model_validate_json(output_text)
        if (
            result.status == "normal" and result.severity != "low"
        ) or (
            result.status == "warning"
            and result.severity not in {"medium", "high"}
        ):
            raise ValueError("Gemini APIのstatusとseverityの組み合わせが不正です。")

        return {
            "source": "gemini",
            **result.model_dump(),
        }

    def extract_invoice_from_image(
        self,
        image_bytes: bytes | None = None,
        file_path: str | Path | None = None,
        mime_type: str | None = None,
    ) -> dict:
        if (image_bytes is None) == (file_path is None):
            raise ValueError("image_bytes または file_path のどちらか一方を指定してください。")

        if file_path is not None:
            path = Path(file_path)
            image_bytes = path.read_bytes()
            detected_mime_type = mimetypes.guess_type(path.name)[0]
        else:
            detected_mime_type = None

        if mime_type in (None, "application/octet-stream"):
            mime_type = detected_mime_type
        if mime_type in (None, "application/octet-stream"):
            if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                mime_type = "image/png"
            elif image_bytes.startswith(b"\xff\xd8\xff"):
                mime_type = "image/jpeg"
            elif image_bytes.startswith(b"%PDF-"):
                mime_type = "application/pdf"

        if mime_type == "image/jpg":
            mime_type = "image/jpeg"
        if mime_type not in {"image/png", "image/jpeg", "application/pdf"}:
            raise ValueError(f"未対応の画像形式です: {mime_type or 'unknown'}")

        api_key = get_gemini_api_key()
        if not api_key:
            raise ValueError("GEMINI_API_KEY が設定されていません。")

        from google import genai
        from google.genai import types

        input_type = "document" if mime_type == "application/pdf" else "image"
        model = get_gemini_model()
        started_at = time.perf_counter()
        try:
            with genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=_gemini_timeout_ms(),
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            ) as client:
                response = _create_with_retry(
                    client.interactions.create,
                    model=model,
                    input=[
                        {
                            "type": "text",
                            "text": (
                                "画像の書類を判定し、必要項目を抽出してください。"
                                "document_typeはinvoice（請求書）、receipt（レシート）、"
                                "ryoshusho（領収書）、other（その他）のいずれかにしてください。"
                                "issuer_nameは会社名または店舗名、document_dateは請求日または購入日です。"
                                "日付はYYYY-MM-DD形式にしてください。"
                                "確認できない発行元・日付・税率内訳・理由は空文字、"
                                "金額は0、invoice_numberはnull、数量と単価はnullにし、"
                                "事実情報は推測で補わないでください。"
                                "インボイス登録番号はTに続く13桁の数字が確認できる場合だけ抽出し、"
                                "不明または形式が違う場合はnullにしてください。"
                                "税率ごとの対象額・消費税額が確認できた場合はtax_rate_breakdownに"
                                "短く記載してください。"
                                "suggested_account_titleは書類の品目・取引内容・発行元から用途を判断し、"
                                "個人事業主の確定申告で使う最も近い勘定科目を必ず1つ返してください。"
                                "候補は消耗品費、旅費交通費、通信費、外注費、支払手数料、"
                                "広告宣伝費、会議費、接待交際費、交際費、地代家賃、水道光熱費、"
                                "新聞図書費、研修費、修繕費、雑費、仕入高、租税公課、保険料、"
                                "荷造運賃、車両費、その他です。"
                                "品目と金額を優先して分類し、通信・交通・家賃・外注・手数料など"
                                "用途が明確なら対応する科目を選んでください。"
                                "情報が乏しい場合も空文字にはせず、最も近い候補を1つ選び、"
                                "account_reasonに推定であることと短い根拠を記載してください。"
                                "layout_typeは必ずai_detectedにしてください。"
                                "itemsには商品明細を含め、ocr_correctionsにはOCR誤認識を"
                                "補正した場合だけ短いメモを記載してください。"
                                "ai_resultは明細と合計の不一致など、確認すべき点があればwarning、"
                                "問題がなければnormalにしてください。"
                                "severityはnormalならlow、問題があればmediumまたはhighにし、"
                                "issuesとrecommendationは短い日本語にしてください。"
                            ),
                        },
                        {
                            "type": input_type,
                            "data": base64.b64encode(image_bytes).decode("ascii"),
                            "mime_type": mime_type,
                        },
                    ],
                    generation_config={
                        "thinking_level": "minimal",
                        "max_output_tokens": 4096,
                    },
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _InvoiceImageResponse.model_json_schema(),
                    },
                )
        finally:
            logger.info(
                "Gemini API 呼び出し: %.2f秒 (operation=image_extraction, model=%s)",
                time.perf_counter() - started_at,
                model,
            )

        output_text = response.output_text
        if not isinstance(output_text, str) or not output_text.strip():
            raise ValueError("Gemini APIから画像抽出結果が返されませんでした。")

        result = _InvoiceImageResponse.model_validate_json(output_text)
        if (
            result.ai_result.status == "normal"
            and result.ai_result.severity != "low"
        ) or (
            result.ai_result.status == "warning"
            and result.ai_result.severity not in {"medium", "high"}
        ):
            raise ValueError("Gemini APIのstatusとseverityの組み合わせが不正です。")

        document_date = self._normalize_invoice_date(result.document_date)
        invoice_number_match = re.search(
            r"\bT\d{13}\b",
            result.invoice_number or "",
            re.IGNORECASE,
        )
        invoice_number = (
            invoice_number_match.group(0).upper()
            if invoice_number_match
            else None
        )
        return {
            "layout_type": result.layout_type or "ai_detected",
            "document_type": result.document_type,
            "issuer_name": result.issuer_name.strip(),
            "company_name": result.issuer_name.strip(),
            "document_date": document_date,
            "invoice_date": document_date,
            "total_amount": result.total_amount,
            "tax_rate_breakdown": result.tax_rate_breakdown.strip(),
            "invoice_number": invoice_number,
            "suggested_account_title": result.suggested_account_title.strip(),
            "account_reason": result.account_reason.strip(),
            "items": [item.model_dump() for item in result.items],
            "ocr_corrections": result.ocr_corrections.strip(),
            "ai_result": result.ai_result.model_dump(),
        }

    @staticmethod
    def _normalize_invoice_date(value: str) -> str:
        match = re.search(
            r"(\d{4})\s*(?:年|[./-])\s*(\d{1,2})\s*"
            r"(?:月|[./-])\s*(\d{1,2})\s*日?",
            value,
        )
        if not match:
            return ""

        try:
            year, month, day = (int(part) for part in match.groups())
            return date(year, month, day).isoformat()
        except ValueError:
            return ""
