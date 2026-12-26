import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI

from api import _BasicAuthMiddleware, _mount_frontend, app, lifespan


def _authorization(username: str, password: str) -> str:
    value = f"{username}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(value).decode("ascii")


def _request(application, path="/", authorization=None, method="GET"):
    messages = []
    headers = []
    if authorization is not None:
        headers.append((b"authorization", authorization.encode("latin-1")))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "headers": headers,
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    coroutine = application(scope, receive, send)
    try:
        coroutine.send(None)
    except StopIteration:
        return messages
    finally:
        coroutine.close()
    raise AssertionError("ASGI test application unexpectedly suspended")


async def _protected_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 204, "headers": []})
    await send({"type": "http.response.body", "body": b""})


class BasicAuthTests(unittest.TestCase):
    def setUp(self):
        self.middleware = _BasicAuthMiddleware(_protected_app)

    def test_missing_or_incomplete_configuration_disables_auth(self):
        for username, password in ((None, None), ("", "password"), ("user", "")):
            with self.subTest(username=username, password=password), patch.dict(os.environ):
                os.environ.pop("BASIC_AUTH_USERNAME", None)
                os.environ.pop("BASIC_AUTH_PASSWORD", None)
                if username is not None:
                    os.environ["BASIC_AUTH_USERNAME"] = username
                if password is not None:
                    os.environ["BASIC_AUTH_PASSWORD"] = password
                self.assertEqual(_request(self.middleware, "/api/invoices/analyze")[0]["status"], 204)

    def test_missing_wrong_and_invalid_credentials_are_rejected(self):
        with patch.dict(os.environ, {
            "BASIC_AUTH_USERNAME": "user",
            "BASIC_AUTH_PASSWORD": "password",
        }):
            for path in ("/", "/assets/app.js", "/api/invoices/analyze"):
                for authorization in (
                    None,
                    _authorization("wrong", "password"),
                    _authorization("user", "wrong"),
                    "Basic !!!",
                    "Bearer token",
                ):
                    with self.subTest(path=path, authorization=authorization):
                        response = _request(self.middleware, path, authorization)[0]
                        self.assertEqual(response["status"], 401)
                        self.assertIn(
                            (b"www-authenticate", b'Basic realm="ocr-ai-tool"'),
                            response["headers"],
                        )

    def test_correct_credentials_allow_access(self):
        with patch.dict(os.environ, {
            "BASIC_AUTH_USERNAME": "user",
            "BASIC_AUTH_PASSWORD": "password:extra",
        }):
            authorization = _authorization("user", "password:extra")
            for path in ("/", "/assets/app.js", "/api/invoices/analyze"):
                with self.subTest(path=path):
                    self.assertEqual(_request(self.middleware, path, authorization)[0]["status"], 204)

    def test_unicode_credentials_allow_access(self):
        with patch.dict(os.environ, {
            "BASIC_AUTH_USERNAME": "利用者",
            "BASIC_AUTH_PASSWORD": "安全な文字列",
        }):
            authorization = _authorization("利用者", "安全な文字列")
            self.assertEqual(_request(self.middleware, "/", authorization)[0]["status"], 204)

    def test_only_health_get_is_exempt(self):
        with patch.dict(os.environ, {
            "BASIC_AUTH_USERNAME": "user",
            "BASIC_AUTH_PASSWORD": "password",
        }):
            self.assertEqual(_request(self.middleware, "/api/health")[0]["status"], 204)
            self.assertEqual(_request(self.middleware, "/api/health", method="POST")[0]["status"], 401)
            self.assertEqual(_request(self.middleware, "/health")[0]["status"], 401)

    def test_middleware_is_installed_on_application(self):
        with patch.dict(os.environ, {
            "BASIC_AUTH_USERNAME": "user",
            "BASIC_AUTH_PASSWORD": "password",
        }):
            for path in ("/", "/index.html", "/assets/app.js", "/documents/1",
                         "/api/invoices/analyze", "/healthz"):
                with self.subTest(path=path):
                    response = _request(app, path)[0]
                    self.assertEqual(response["status"], 401)
                    self.assertIn(
                        (b"www-authenticate", b'Basic realm="ocr-ai-tool"'),
                        response["headers"],
                    )

    def test_frontend_mount_is_protected(self):
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            (dist / "assets").mkdir()
            (dist / "index.html").write_text("frontend", encoding="utf-8")
            (dist / "assets" / "app.js").write_text("app", encoding="utf-8")
            application = FastAPI()
            application.add_middleware(_BasicAuthMiddleware)
            _mount_frontend(application, dist)
            with patch.dict(os.environ, {
                "BASIC_AUTH_USERNAME": "user",
                "BASIC_AUTH_PASSWORD": "password",
            }):
                for path in ("/", "/index.html", "/assets/app.js", "/documents/1"):
                    with self.subTest(path=path):
                        self.assertEqual(_request(application, path)[0]["status"], 401)

    def test_configuration_is_read_on_each_request(self):
        with patch.dict(os.environ):
            os.environ.pop("BASIC_AUTH_USERNAME", None)
            os.environ.pop("BASIC_AUTH_PASSWORD", None)
            self.assertEqual(_request(app, "/api/missing")[0]["status"], 404)
            os.environ["BASIC_AUTH_USERNAME"] = "user"
            os.environ["BASIC_AUTH_PASSWORD"] = "password"
            self.assertEqual(_request(app, "/api/missing")[0]["status"], 401)
            self.assertEqual(
                _request(app, "/api/missing", authorization=_authorization("user", "password"))[0]["status"],
                404,
            )

    def test_startup_warns_if_auth_is_disabled(self):
        async def run_lifespan():
            async with lifespan(app):
                pass

        for username, password in (("", ""), ("user", "")):
            with self.subTest(username=username, password=password), patch.dict(os.environ, {
                "BASIC_AUTH_USERNAME": username,
                "BASIC_AUTH_PASSWORD": password,
            }), patch("api.init_db"), patch("api.init_document_db"), patch("api.logger.warning") as warning:
                coroutine = run_lifespan()
                try:
                    with self.assertRaises(StopIteration):
                        coroutine.send(None)
                finally:
                    coroutine.close()
                warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()
