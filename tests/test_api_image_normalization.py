import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

import api


class ImageNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.tempdir_patch = patch.object(tempfile, "tempdir", self.directory.name)
        self.tempdir_patch.start()
        self.addCleanup(self.tempdir_patch.stop)

    def test_exif_rotation_resize_and_rgb(self):
        source = self.root / "image.png"
        image = Image.new("RGBA", (2000, 1000), "red")
        exif = image.getexif()
        exif[274] = 6
        image.save(source, exif=exif)

        result, mime_type = api._normalize_image_file(
            str(source), source.name, "application/octet-stream"
        )
        self.assertNotEqual(result, str(source))
        self.assertEqual(mime_type, "image/jpeg")
        with Image.open(result) as normalized:
            self.assertEqual(normalized.format, "JPEG")
            self.assertEqual(normalized.mode, "RGB")
            self.assertEqual(normalized.size, (800, 1600))
            self.assertNotIn(274, normalized.getexif())

    def test_heif_and_small_images(self):
        source = self.root / "image.heic"
        Image.new("RGB", (40, 20), "white").save(source, format="HEIF")
        result, mime_type = api._normalize_image_file(str(source), source.name, None)
        self.assertEqual(mime_type, "image/jpeg")
        with Image.open(result) as normalized:
            self.assertEqual(normalized.size, (40, 20))
            self.assertEqual(normalized.format, "JPEG")

    def test_pdf_is_unchanged(self):
        self.assertEqual(
            api._normalize_image_file("document.pdf", "document.pdf", "application/pdf"),
            ("document.pdf", "application/pdf"),
        )

    def test_upload_preserves_original_and_cleans_temp_files(self):
        image_data = io.BytesIO()
        Image.new("RGBA", (20, 10), "red").save(image_data, format="PNG")
        original = image_data.getvalue()
        upload = SimpleNamespace(
            filename="image.png",
            content_type="image/png",
            file=io.BytesIO(original),
        )
        record = MagicMock()
        analyzed_paths = []

        def analyze(path, filename, mime_type, mode):
            analyzed_paths.append(Path(path))
            self.assertEqual((filename, mime_type, mode), ("image.png", "image/jpeg", "hybrid"))
            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG")
            return record

        with (
            patch.object(api, "UPLOADS_DIR", self.root),
            patch.object(api, "_analyze_invoice_path", side_effect=analyze),
            patch.object(api, "create_document", return_value=(1, [])),
        ):
            api.analyze_invoice(upload, "hybrid")

        self.assertFalse(analyzed_paths[0].exists())
        remaining = list(self.root.iterdir())
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].read_bytes(), original)

    def test_failed_analysis_cleans_temporary_files(self):
        image_data = io.BytesIO()
        Image.new("RGB", (10, 10)).save(image_data, format="PNG")
        upload = SimpleNamespace(
            filename="image.png",
            content_type="image/png",
            file=io.BytesIO(image_data.getvalue()),
        )
        with patch.object(api, "_analyze_invoice_path", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                api.analyze_invoice(upload, "hybrid")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_extensionless_image_can_be_reanalyzed(self):
        image_data = io.BytesIO()
        Image.new("RGB", (10, 10)).save(image_data, format="PNG")
        upload = SimpleNamespace(
            filename="image",
            content_type="image/png",
            file=io.BytesIO(image_data.getvalue()),
        )
        record = MagicMock(needs_review=False)
        with (
            patch.object(api, "UPLOADS_DIR", self.root),
            patch.object(api, "_analyze_invoice_path", return_value=record) as analyze,
            patch.object(api, "create_document", return_value=(1, [])),
            patch.object(api, "update_document", return_value=(True, [])),
        ):
            api.analyze_invoice(upload, "hybrid")
            source = next(self.root.iterdir())
            with patch.object(api, "get_document_source", return_value={
                "filename": "image",
                "file_path": str(source),
            }):
                api.reanalyze_saved_document(1)

        self.assertEqual(source.suffix, ".png")
        self.assertEqual(analyze.call_args.args[2], "image/jpeg")

    def test_reanalysis_normalizes_original_and_cleans_temporary_file(self):
        source = self.root / "image.heic"
        Image.new("RGB", (20, 10), "white").save(source, format="HEIF")
        original = source.read_bytes()
        record = MagicMock(needs_review=False)
        analyzed_paths = []

        def analyze(path, filename, mime_type):
            analyzed_paths.append(Path(path))
            self.assertEqual((filename, mime_type), ("image.heic", "image/jpeg"))
            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG")
            return record

        with (
            patch.object(api, "UPLOADS_DIR", self.root),
            patch.object(api, "get_document_source", return_value={
                "filename": "image.heic",
                "file_path": str(source),
            }),
            patch.object(api, "_analyze_invoice_path", side_effect=analyze),
            patch.object(api, "update_document", return_value=(True, [])),
        ):
            api.reanalyze_saved_document(1)

        self.assertFalse(analyzed_paths[0].exists())
        self.assertEqual(source.read_bytes(), original)

    def test_failed_jpeg_save_cleans_temporary_file(self):
        source = self.root / "image.png"
        Image.new("RGB", (10, 10)).save(source)
        with patch.object(Image.Image, "save", side_effect=OSError("save failed")):
            with self.assertRaises(OSError):
                api._normalize_image_file(str(source), source.name, "image/png")
        self.assertEqual(list(self.root.iterdir()), [source])


if __name__ == "__main__":
    unittest.main()
