import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI, HTTPException
from starlette.routing import Match, get_route_path

from api import _mount_frontend


def _test_app(dist_dir: Path) -> FastAPI:
    app = FastAPI()

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.post("/api/submit")
    def submit():
        return {"submitted": True}

    _mount_frontend(app, dist_dir)
    return app


def _resolve(app: FastAPI, path: str, method: str = "GET"):
    scope = {"type": "http", "path": path, "method": method, "root_path": ""}
    partial = False
    for route in app.router.routes:
        match, child_scope = route.matches(scope)
        if match == Match.FULL:
            return 200, route, {**scope, **child_scope}
        partial = partial or match == Match.PARTIAL
    return (405 if partial else 404), None, scope


class FrontendRoutingTests(unittest.TestCase):
    def test_api_works_without_dist(self):
        with tempfile.TemporaryDirectory() as directory:
            app = _test_app(Path(directory) / "missing")
            status, route, _ = _resolve(app, "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(route.endpoint(), {"status": "ok"})
            self.assertEqual(_resolve(app, "/")[0], 404)
            self.assertEqual(_resolve(app, "/api/submit")[0], 405)

    def test_frontend_and_api_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            (dist / "assets").mkdir()
            (dist / "index.html").write_text("<html>frontend</html>", encoding="utf-8")
            (dist / "assets" / "app.js").write_text("app", encoding="utf-8")
            (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
            app = _test_app(dist)
            for path in ("/", "/documents/1"):
                status, route, scope = _resolve(app, path)
                self.assertEqual(status, 200)
                response = route.endpoint(**scope["path_params"])
                self.assertEqual(Path(response.path).read_text(encoding="utf-8"), "<html>frontend</html>")

            _, route, scope = _resolve(app, "/assets/app.js")
            asset_path, stat = route.app.lookup_path(get_route_path(scope).lstrip("/"))
            self.assertIsNotNone(stat)
            self.assertEqual(Path(asset_path).read_text(encoding="utf-8"), "app")
            self.assertIsNone(route.app.lookup_path("missing.js")[1])
            _, route, scope = _resolve(app, "/favicon.svg")
            self.assertEqual(Path(route.endpoint(**scope["path_params"]).path), dist / "favicon.svg")
            self.assertEqual(_resolve(app, "/api/health")[1].endpoint(), {"status": "ok"})
            self.assertEqual(_resolve(app, "/api/submit", "POST")[1].endpoint(), {"submitted": True})
            self.assertEqual(_resolve(app, "/api/submit")[0], 405)
            self.assertEqual(_resolve(app, "/api/missing")[0], 404)
            self.assertEqual(_resolve(app, "/api")[0], 404)
            self.assertEqual(_resolve(app, "/healthz")[0], 404)

    def test_missing_assets_directory_does_not_break_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            (dist / "index.html").write_text("frontend", encoding="utf-8")
            app = _test_app(dist)
            _, route, scope = _resolve(app, "/page")
            self.assertEqual(Path(route.endpoint(**scope["path_params"]).path).read_text(), "frontend")
            _, route, scope = _resolve(app, "/assets/missing.js")
            with self.assertRaises(HTTPException) as raised:
                route.endpoint(**scope["path_params"])
            self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
