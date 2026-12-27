import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit


_R2_VARIABLES = (
    "R2_ACCOUNT_ID",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "R2_BUCKET_NAME",
)


class OriginalStorage:
    def __init__(self, uploads_dir: Path) -> None:
        self.uploads_dir = uploads_dir
        values = {name: os.environ.get(name, "").strip() for name in _R2_VARIABLES}
        if any(values.values()) and not all(values.values()):
            raise RuntimeError("R2 の環境変数は4項目すべて設定してください。")
        self.bucket = values["R2_BUCKET_NAME"]
        self.client = None
        if self.bucket:
            account_id = values["R2_ACCOUNT_ID"]
            if not re.fullmatch(r"[a-zA-Z0-9]+", account_id):
                raise RuntimeError("R2_ACCOUNT_ID の形式が不正です。")
            import boto3

            self.client = boto3.client(
                "s3",
                endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
                aws_access_key_id=values["R2_ACCESS_KEY_ID"],
                aws_secret_access_key=values["R2_SECRET_ACCESS_KEY"],
                region_name="auto",
            )

    def new_reference(self, suffix: str) -> str:
        name = f"{uuid.uuid4().hex}{suffix}"
        if self.client is not None:
            return f"r2://{self.bucket}/{name}"
        return str(self.uploads_dir / name)

    def _r2_key(self, reference: str) -> str:
        parts = urlsplit(reference)
        key = parts.path.lstrip("/")
        if (
            self.client is None
            or parts.netloc != self.bucket
            or not key
            or "/" in key
            or key in {".", ".."}
            or parts.query
            or parts.fragment
        ):
            raise RuntimeError("保存済みの R2 原本を利用できません。R2 設定を確認してください。")
        return key

    def _local_path(self, reference: str) -> Path:
        path = Path(reference).resolve()
        if path.parent != self.uploads_dir.resolve():
            raise FileNotFoundError("原本ファイルが見つかりません。")
        return path

    def save(self, source: str, reference: str) -> None:
        if reference.startswith("r2://"):
            key = self._r2_key(reference)
            assert self.client is not None
            self.client.upload_file(source, self.bucket, key)
        else:
            shutil.copyfile(source, self._local_path(reference))

    def materialize(self, reference: str) -> tuple[Path, bool]:
        if not reference.startswith("r2://"):
            path = self._local_path(reference)
            if not path.is_file():
                raise FileNotFoundError("原本ファイルが見つかりません。")
            return path, False

        key = self._r2_key(reference)
        assert self.client is not None
        with tempfile.NamedTemporaryFile(suffix=Path(key).suffix, delete=False) as file:
            path = Path(file.name)
        completed = False
        try:
            try:
                self.client.download_file(self.bucket, key, str(path))
            except self.client.exceptions.ClientError as error:
                code = error.response.get("Error", {}).get("Code", "")
                if code in {"404", "NoSuchKey", "NotFound"}:
                    raise FileNotFoundError("原本ファイルが見つかりません。") from error
                raise
            completed = True
            return path, True
        finally:
            if not completed:
                path.unlink(missing_ok=True)

    def delete(self, reference: str) -> None:
        if reference.startswith("r2://"):
            key = self._r2_key(reference)
            assert self.client is not None
            self.client.delete_object(Bucket=self.bucket, Key=key)
        else:
            self._local_path(reference).unlink(missing_ok=True)
