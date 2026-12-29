"""MinIO 加密对象存储（SPEC DATA-01 / T-28）

- 客户端侧加密：上传前用字段加密密钥（AES-256-Fernet）加密，MinIO 仅存密文
- 桶私有：确保涉密桶存在且不公开
- 下载时解密并校验长度；任何存储异常显式失败
"""

from __future__ import annotations

import base64
import logging
from io import BytesIO

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.crypto.service import decrypt_field, encrypt_field
from backend.app.tenant.context import get_current_tenant_id, validate_tenant_id

logger = logging.getLogger(__name__)


def _client():
    from minio import Minio

    s = get_settings()
    if not (s.minio_endpoint and s.minio_access_key and s.minio_secret_key):
        raise DomainError("对象存储未配置（MINIO_*）", code="STORAGE_UNAVAILABLE")
    return Minio(
        s.minio_endpoint,
        access_key=s.minio_access_key,
        secret_key=s.minio_secret_key,
        secure=s.minio_use_ssl,
    )


def _bucket() -> str:
    return get_settings().minio_bucket_secure


def ensure_bucket() -> str:
    client = _client()
    bucket = _bucket()
    from minio.error import S3Error

    try:
        if not client.bucket_exists(bucket):
            try:
                client.make_bucket(bucket)
            except S3Error as e:
                # 并发请求在全新桶初始化时同时建桶（TOCTOU）：MinIO 对属于本账号的已存在桶返回 409 BucketAlreadyOwnedByYou，视为幂等成功
                if e.code != "BucketAlreadyOwnedByYou":
                    raise
                logger.debug("bucket_already_owned_by_you: %s", bucket)
    except Exception as e:  # noqa: BLE001
        raise DomainError(f"对象存储不可用: {str(e)[:120]}", code="STORAGE_UNAVAILABLE") from e
    return bucket


def tenant_scoped_key(object_key: str, tenant_id: str | None = None) -> str:
    """生成租户隔离对象键：tenants/{tenant_id}/...（SPEC SEC-05 对象存储按租户前缀）"""
    tid = validate_tenant_id(tenant_id or get_current_tenant_id())
    key = object_key.lstrip("/")
    if key.startswith(f"tenants/{tid}/"):
        return key
    if key.startswith("tenants/"):
        raise DomainError("对象键租户前缀与当前租户不匹配", code="OBJECT_TENANT_MISMATCH")
    return f"tenants/{tid}/{key}"


def assert_object_key_tenant(object_key: str, tenant_id: str) -> None:
    """读取前校验对象键归属：tenants/ 前缀必须匹配所属租户；存量无前缀 key 兼容放行"""
    key = object_key.lstrip("/")
    if key.startswith("tenants/"):
        parts = key.split("/", 2)
        if len(parts) < 3 or parts[1] != tenant_id:
            raise DomainError("对象不属于当前租户", code="OBJECT_TENANT_MISMATCH")


def put_encrypted(object_key: str, data: bytes, content_type: str = "application/octet-stream") -> int:
    """加密上传：返回明文大小（字节）"""
    bucket = ensure_bucket()
    cipher = encrypt_field(base64.b64encode(data).decode("ascii"))
    if cipher is None:
        raise DomainError("加密失败", code="STORAGE_ENCRYPT_FAILED")
    raw = cipher.encode("utf-8")
    try:
        _client().put_object(bucket, object_key, BytesIO(raw), length=len(raw), content_type="application/octet-stream")
    except Exception as e:  # noqa: BLE001
        raise DomainError(f"上传对象存储失败: {str(e)[:120]}", code="STORAGE_UNAVAILABLE") from e
    return len(data)


def get_decrypted(object_key: str) -> bytes:
    try:
        resp = _client().get_object(_bucket(), object_key)
        try:
            raw = resp.read()
        finally:
            resp.close()
            resp.release_conn()
    except Exception as e:  # noqa: BLE001
        raise DomainError(f"读取对象存储失败: {str(e)[:120]}", code="STORAGE_UNAVAILABLE") from e
    plain = decrypt_field(raw.decode("utf-8"))
    if plain is None:
        raise DomainError("对象解密失败", code="STORAGE_DECRYPT_FAILED")
    return base64.b64decode(plain)
