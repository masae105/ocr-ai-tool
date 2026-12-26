import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx
from google.genai import Client as GeminiClient
from google.genai._interactions_errors import BadRequestError, InternalServerError
from google.genai.errors import ServerError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_config import get_gemini_fallback_model, get_gemini_model
from ai_gemini_provider import GeminiProvider


def _interactions_error(error_type, status):
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(status, request=request)
    return error_type("test error", response=response, body={})


class GeminiTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.api_key = patch("ai_gemini_provider.get_gemini_api_key", return_value="test")
        self.model = patch("ai_gemini_provider.get_gemini_model", return_value="test-model")
        self.fallback = patch(
            "ai_gemini_provider.get_gemini_fallback_model",
            return_value="gemini-2.5-flash-lite",
        )
        self.client = patch("google.genai.Client")
        self.api_key.start()
        self.model_mock = self.model.start()
        self.fallback_mock = self.fallback.start()
        self.client_mock = self.client.start()
        self.addCleanup(self.api_key.stop)
        self.addCleanup(self.model.stop)
        self.addCleanup(self.fallback.stop)
        self.addCleanup(self.client.stop)
        self.interactions = self.client_mock.return_value.__enter__.return_value.interactions

    def test_analysis_uses_default_timeout(self):
        self.interactions.create.return_value = SimpleNamespace(output_text=json.dumps({
            "status": "normal",
            "severity": "low",
            "issues": [],
            "recommendation": "",
        }))
        with patch.dict(os.environ):
            os.environ.pop("GEMINI_TIMEOUT_SECONDS", None)
            GeminiProvider().analyze({})

        options = self.client_mock.call_args.kwargs["http_options"]
        self.assertEqual(options.timeout, 90_000)
        self.assertEqual(options.retry_options.attempts, 1)

    def test_image_extraction_uses_configured_timeout(self):
        self.interactions.create.return_value = SimpleNamespace(output_text=json.dumps({
            "layout_type": "ai_detected",
            "document_type": "invoice",
            "issuer_name": "",
            "document_date": "",
            "total_amount": 0,
            "tax_rate_breakdown": "",
            "invoice_number": None,
            "suggested_account_title": "",
            "account_reason": "",
            "items": [],
            "ai_result": {
                "status": "normal",
                "severity": "low",
                "issues": [],
                "recommendation": "",
            },
        }))
        with patch.dict(os.environ, {"GEMINI_TIMEOUT_SECONDS": "120.5"}):
            GeminiProvider().extract_invoice_from_image(
                image_bytes=b"image", mime_type="image/jpeg"
            )

        options = self.client_mock.call_args.kwargs["http_options"]
        self.assertEqual(options.timeout, 120_500)
        self.assertEqual(options.retry_options.attempts, 1)

    def test_invalid_timeout_is_rejected(self):
        for value in ("0", "-1", "nan", "inf", "invalid", ""):
            with self.subTest(value=value), patch.dict(
                os.environ, {"GEMINI_TIMEOUT_SECONDS": value}
            ):
                with self.assertRaisesRegex(ValueError, "GEMINI_TIMEOUT_SECONDS"):
                    GeminiProvider().analyze({})
        self.client_mock.assert_not_called()

    def test_analysis_retries_503_twice_then_succeeds(self):
        error = _interactions_error(InternalServerError, 503)
        self.interactions.create.side_effect = [
            error,
            error,
            SimpleNamespace(output_text=json.dumps({
                "status": "normal",
                "severity": "low",
                "issues": [],
                "recommendation": "",
            })),
        ]
        with patch("ai_gemini_provider.time.sleep") as sleep:
            result = GeminiProvider().analyze({})

        self.assertEqual(result["status"], "normal")
        self.assertEqual(self.interactions.create.call_count, 3)
        sleep.assert_has_calls([call(1), call(2)])
        self.assertEqual(sleep.call_count, 2)

    def test_image_extraction_propagates_503_after_fallback(self):
        error = _interactions_error(InternalServerError, 503)
        self.interactions.create.side_effect = error
        with patch("ai_gemini_provider.time.sleep") as sleep:
            with self.assertRaises(InternalServerError) as raised:
                GeminiProvider().extract_invoice_from_image(
                    image_bytes=b"image", mime_type="image/jpeg"
                )

        self.assertIs(raised.exception, error)
        self.assertEqual(self.interactions.create.call_count, 4)
        self.assertEqual(
            [request.kwargs["model"] for request in self.interactions.create.call_args_list],
            ["test-model", "test-model", "test-model", "gemini-2.5-flash-lite"],
        )
        sleep.assert_has_calls([call(1), call(2)])
        self.assertEqual(sleep.call_count, 2)

    def test_image_extraction_falls_back_after_503(self):
        error = _interactions_error(InternalServerError, 503)
        self.interactions.create.side_effect = [
            error, error, error,
            SimpleNamespace(output_text=json.dumps({
                "layout_type": "ai_detected",
                "document_type": "invoice",
                "issuer_name": "",
                "document_date": "",
                "total_amount": 0,
                "tax_rate_breakdown": "",
                "invoice_number": None,
                "suggested_account_title": "",
                "account_reason": "",
                "items": [],
                "ai_result": {
                    "status": "normal",
                    "severity": "low",
                    "issues": [],
                    "recommendation": "",
                },
            })),
        ]
        with patch("ai_gemini_provider.time.sleep"):
            result = GeminiProvider().extract_invoice_from_image(
                image_bytes=b"image", mime_type="image/jpeg"
            )

        self.assertEqual(result["document_type"], "invoice")
        requests = self.interactions.create.call_args_list
        self.assertEqual(
            [request.kwargs["model"] for request in requests],
            ["test-model", "test-model", "test-model", "gemini-2.5-flash-lite"],
        )
        self.assertEqual(requests[0].kwargs["generation_config"]["thinking_level"], "minimal")
        self.assertNotIn("thinking_level", requests[3].kwargs["generation_config"])
        self.assertEqual(requests[0].kwargs["input"], requests[3].kwargs["input"])
        self.assertEqual(requests[0].kwargs["response_format"], requests[3].kwargs["response_format"])

    def test_primary_25_model_omits_unsupported_thinking_level(self):
        self.model_mock.return_value = "gemini-2.5-flash"
        self.interactions.create.return_value = SimpleNamespace(output_text=json.dumps({
            "status": "normal", "severity": "low", "issues": [], "recommendation": "",
        }))
        GeminiProvider().analyze({})
        request = self.interactions.create.call_args.kwargs
        self.assertEqual(request["model"], "gemini-2.5-flash")
        self.assertNotIn("thinking_level", request["generation_config"])

    def test_analysis_uses_default_model(self):
        self.model_mock.side_effect = get_gemini_model
        self.interactions.create.return_value = SimpleNamespace(output_text=json.dumps({
            "status": "normal", "severity": "low", "issues": [], "recommendation": "",
        }))
        with patch("ai_config._load_dotenv_once"), patch.dict(os.environ):
            os.environ.pop("GEMINI_MODEL", None)
            GeminiProvider().analyze({})

        request = self.interactions.create.call_args.kwargs
        self.assertEqual(request["model"], "gemini-3.5-flash-lite")
        self.assertEqual(request["generation_config"]["thinking_level"], "minimal")

    def test_same_fallback_model_is_not_retried(self):
        self.fallback_mock.return_value = "test-model"
        error = _interactions_error(InternalServerError, 503)
        self.interactions.create.side_effect = error
        with patch("ai_gemini_provider.time.sleep"):
            with self.assertRaises(InternalServerError):
                GeminiProvider().analyze({})
        self.assertEqual(self.interactions.create.call_count, 3)

    def test_exhausted_non_503_error_does_not_use_fallback(self):
        error = _interactions_error(InternalServerError, 500)
        self.interactions.create.side_effect = error
        with patch("ai_gemini_provider.time.sleep"):
            with self.assertRaises(InternalServerError):
                GeminiProvider().analyze({})
        self.assertEqual(self.interactions.create.call_count, 3)
        self.fallback_mock.assert_not_called()

    def test_non_retryable_error_is_raised_immediately(self):
        error = _interactions_error(BadRequestError, 400)
        self.interactions.create.side_effect = error
        with patch("ai_gemini_provider.time.sleep") as sleep:
            with self.assertRaises(BadRequestError):
                GeminiProvider().analyze({})

        self.assertEqual(self.interactions.create.call_count, 1)
        sleep.assert_not_called()

    def test_public_server_error_is_retried(self):
        self.interactions.create.side_effect = [
            ServerError(503, {"error": {"status": "UNAVAILABLE"}}),
            SimpleNamespace(output_text=json.dumps({
                "status": "normal",
                "severity": "low",
                "issues": [],
                "recommendation": "",
            })),
        ]
        with patch("ai_gemini_provider.time.sleep") as sleep:
            GeminiProvider().analyze({})

        self.assertEqual(self.interactions.create.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_sdk_503_responses_are_retried(self):
        requests = []

        def handle(request):
            requests.append(request)
            if len(requests) < 3:
                return httpx.Response(503, json={"error": {
                    "code": 503, "message": "busy", "status": "UNAVAILABLE",
                }})
            text = json.dumps({
                "status": "normal", "severity": "low",
                "issues": [], "recommendation": "",
            })
            return httpx.Response(200, json={
                "id": "test", "status": "completed", "model": "test-model",
                "steps": [{"type": "model_output", "content": [
                    {"type": "text", "text": text},
                ]}],
            })

        def client_factory(**kwargs):
            kwargs["http_options"].client_args = {"transport": httpx.MockTransport(handle)}
            return GeminiClient(**kwargs)

        self.client_mock.side_effect = client_factory
        with patch("ai_gemini_provider.time.sleep") as sleep:
            result = GeminiProvider().analyze({})

        self.assertEqual(result["status"], "normal")
        self.assertEqual(len(requests), 3)
        self.assertEqual(sleep.call_args_list, [call(1), call(2)])

    def test_sdk_uses_fallback_after_three_503_responses(self):
        requests = []
        self.model_mock.return_value = "gemini-2.5-flash"

        def handle(request):
            requests.append(json.loads(request.content))
            if len(requests) <= 3:
                return httpx.Response(503, json={"error": {
                    "code": 503, "message": "busy", "status": "UNAVAILABLE",
                }})
            text = json.dumps({
                "status": "normal", "severity": "low",
                "issues": [], "recommendation": "",
            })
            return httpx.Response(200, json={
                "id": "test", "status": "completed", "model": "gemini-2.5-flash-lite",
                "steps": [{"type": "model_output", "content": [
                    {"type": "text", "text": text},
                ]}],
            })

        def client_factory(**kwargs):
            kwargs["http_options"].client_args = {"transport": httpx.MockTransport(handle)}
            return GeminiClient(**kwargs)

        self.client_mock.side_effect = client_factory
        with patch("ai_gemini_provider.time.sleep") as sleep:
            result = GeminiProvider().analyze({})

        self.assertEqual(result["status"], "normal")
        self.assertEqual(
            [request["model"] for request in requests],
            ["gemini-2.5-flash"] * 3 + ["gemini-2.5-flash-lite"],
        )
        self.assertTrue(all(
            "thinking_level" not in request["generation_config"] for request in requests
        ))
        self.assertEqual(sleep.call_args_list, [call(1), call(2)])


class GeminiModelConfigTests(unittest.TestCase):
    def test_default_and_configured_models(self):
        with patch("ai_config._load_dotenv_once"), patch.dict(os.environ):
            os.environ.pop("GEMINI_MODEL", None)
            os.environ.pop("GEMINI_FALLBACK_MODEL", None)
            self.assertEqual(get_gemini_model(), "gemini-3.5-flash-lite")
            self.assertEqual(get_gemini_fallback_model(), "gemini-2.5-flash-lite")
            os.environ["GEMINI_MODEL"] = " custom-primary "
            os.environ["GEMINI_FALLBACK_MODEL"] = " custom-fallback "
            self.assertEqual(get_gemini_model(), "custom-primary")
            self.assertEqual(get_gemini_fallback_model(), "custom-fallback")


if __name__ == "__main__":
    unittest.main()
