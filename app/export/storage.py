"""对象存储：客户自有存储（S3 兼容）或本地目录（仅开发/测试）。

硬约束：桶名与访问凭证只从环境变量读取（见 `app.config`），本模块不含任何默认
桶名 / AK / SK；`S3Storage` 在缺少配置时直接抛 `ConfigError`。

下载链接统一是「预签名 URL + 24 小时过期」：
- S3 后端：SigV4 预签名（`X-Amz-Expires=86400`），过期由对象存储自己判定；
- 本地后端：本服务签发的 HMAC 令牌，同样的 24 小时过期语义，`/download` 端点校验，
  过期返回 410 —— 两种后端对调用方是同一套行为，测试覆盖两者。
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode

from app.errors import DownloadLinkExpired, DownloadLinkInvalid

PRESIGN_MAX_SECONDS = 604_800  # SigV4 上限 7 天
DOWNLOAD_PATH = "/api/sop-review/exports/download"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class StorageBackend(Protocol):
    name: str

    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def presign_get(
        self,
        key: str,
        ttl_seconds: int,
        org_id: str = "",
        site_id: str = "",
        expires_at: datetime | None = None,
    ) -> tuple[str, datetime]: ...


def _safe_key(key: str) -> str:
    parts = [part for part in key.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"对象 key 非法：{key!r}")
    return "/".join(parts)


@dataclass
class LocalStorage:
    """开发/测试用：文件落在本地目录，链接由本服务签发并校验。"""

    root: Path
    public_base_url: str
    signing_secret: str
    name: str = "local"

    def _path(self, key: str) -> Path:
        root = Path(self.root).resolve()
        target = (root / _safe_key(key)).resolve()
        if root not in target.parents and target != root:
            raise ValueError("对象 key 越界")
        return target

    def put(self, key: str, data: bytes, content_type: str) -> None:  # noqa: ARG002 - 接口一致
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    # —— 链接签名（令牌绑定租户，越权 key 即使签名正确也过不了服务层归属校验）——
    def sign(self, key: str, expires_at_epoch: int, org_id: str = "", site_id: str = "") -> str:
        message = f"{key}\n{expires_at_epoch}\n{org_id}\n{site_id}".encode()
        return hmac.new(self.signing_secret.encode(), message, hashlib.sha256).hexdigest()

    def presign_get(
        self,
        key: str,
        ttl_seconds: int,
        org_id: str = "",
        site_id: str = "",
        expires_at: datetime | None = None,
    ) -> tuple[str, datetime]:
        expires_at = expires_at or (_utcnow() + timedelta(seconds=ttl_seconds))
        epoch = int(expires_at.replace(tzinfo=timezone.utc).timestamp())
        query = urlencode(
            {
                "key": key,
                "exp": epoch,
                "org_id": org_id,
                "site_id": site_id,
                "sig": self.sign(key, epoch, org_id, site_id),
            }
        )
        return f"{self.public_base_url}{DOWNLOAD_PATH}?{query}", expires_at

    def verify(self, key: str, exp: int, sig: str, org_id: str = "", site_id: str = "") -> None:
        if exp < int(_utcnow().replace(tzinfo=timezone.utc).timestamp()):
            raise DownloadLinkExpired("下载链接已过期（有效期 24 小时），请重新发起导出。")
        if not hmac.compare_digest(self.sign(key, int(exp), org_id, site_id), str(sig)):
            raise DownloadLinkInvalid("下载链接签名无效。")


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


@dataclass
class S3Storage:
    """S3 兼容对象存储（客户自有；MinIO / 阿里云 OSS / 华为云 OBS 的 S3 接口均可）。

    只用标准库实现 SigV4，不引入任何第三方云 SDK（需求：不得引入向境外发送数据的 SDK）。
    """

    endpoint: str
    bucket: str
    access_key: str
    secret_key: str
    region: str = ""
    addressing_style: str = "path"
    name: str = "s3"

    def __post_init__(self) -> None:
        if not (self.endpoint and self.bucket and self.access_key and self.secret_key):
            raise ValueError("对象存储配置不完整")
        self.endpoint = self.endpoint.rstrip("/")
        self.region = self.region or "us-east-1"

    # —— URL 组装 ——
    def _host_and_path(self, key: str) -> tuple[str, str]:
        scheme, _, host = self.endpoint.partition("://")
        host = host.split("/")[0]
        prefix = self.endpoint.split(host, 1)[1].strip("/") if host in self.endpoint else ""
        safe = "/".join(quote(part, safe="") for part in _safe_key(key).split("/"))
        if self.addressing_style == "virtual":
            host = f"{self.bucket}.{host}"
            path = f"/{safe}"
        else:
            path = f"/{self.bucket}/{safe}"
        if prefix:
            path = f"/{prefix}{path}"
        return f"{scheme or 'https'}://{host}", path

    def _signing_key(self, datestamp: str) -> bytes:
        k_date = _hmac(f"AWS4{self.secret_key}".encode(), datestamp)
        k_region = _hmac(k_date, self.region)
        k_service = _hmac(k_region, "s3")
        return _hmac(k_service, "aws4_request")

    def presign_get(
        self,
        key: str,
        ttl_seconds: int,
        org_id: str = "",
        site_id: str = "",
        expires_at: datetime | None = None,  # noqa: ARG002 - S3 以 TTL 为准
    ) -> tuple[str, datetime]:
        ttl = max(1, min(int(ttl_seconds), PRESIGN_MAX_SECONDS))
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        host_url, path = self._host_and_path(key)
        host = host_url.split("://", 1)[1]

        params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{datestamp}/{self.region}/s3/aws4_request",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(ttl),
            "X-Amz-SignedHeaders": "host",
        }
        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items())
        )
        canonical_request = "\n".join(
            ["GET", path, canonical_query, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"]
        )
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()]
        )
        signature = hmac.new(self._signing_key(datestamp), string_to_sign.encode(), hashlib.sha256).hexdigest()
        url = f"{host_url}{path}?{canonical_query}&X-Amz-Signature={signature}"
        return url, now.replace(tzinfo=None) + timedelta(seconds=ttl)

    # —— 读写 ——
    def _authorized_headers(self, method: str, key: str, payload_hash: str) -> dict[str, str]:
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        host_url, path = self._host_and_path(key)
        host = host_url.split("://", 1)[1]
        canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_request = "\n".join([method, path, "", canonical_headers, signed_headers, payload_hash])
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()]
        )
        signature = hmac.new(self._signing_key(datestamp), string_to_sign.encode(), hashlib.sha256).hexdigest()
        return {
            "Host": host,
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
        }

    def put(self, key: str, data: bytes, content_type: str) -> None:
        import urllib.request

        host_url, path = self._host_and_path(key)
        payload_hash = hashlib.sha256(data).hexdigest()
        headers = self._authorized_headers("PUT", key, payload_hash)
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(data))
        request = urllib.request.Request(f"{host_url}{path}", data=data, headers=headers, method="PUT")
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - 配置的自家端点
            if response.status not in (200, 201):
                raise RuntimeError(f"对象存储上传失败：HTTP {response.status}")

    def get(self, key: str) -> bytes:
        import urllib.request

        host_url, path = self._host_and_path(key)
        empty_hash = hashlib.sha256(b"").hexdigest()
        headers = self._authorized_headers("GET", key, empty_hash)
        request = urllib.request.Request(f"{host_url}{path}", headers=headers, method="GET")
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.read()


def build_storage(settings) -> StorageBackend:  # noqa: ANN001 - 避免循环导入
    from app.config import STORAGE_S3

    if settings.storage_backend == STORAGE_S3:
        return S3Storage(
            endpoint=settings.s3_endpoint,
            bucket=settings.bucket,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            region=settings.s3_region,
            addressing_style=settings.s3_addressing_style,
        )
    return LocalStorage(
        root=Path(settings.local_dir),
        public_base_url=settings.public_base_url,
        signing_secret=settings.signing_secret,
    )


def object_key(export_id: str, file_name: str) -> str:
    return f"exports/{export_id}/{file_name}"


__all__ = [
    "DOWNLOAD_PATH",
    "LocalStorage",
    "PRESIGN_MAX_SECONDS",
    "S3Storage",
    "StorageBackend",
    "build_storage",
    "object_key",
]
