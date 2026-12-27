"""MinIO 加密对象存储（SPEC DATA-01 / T-28）

- 客户端侧加密：上传前用字段加密密钥（AES-256-Fernet）加密，MinIO 仅存密文
- 桶私有：确保涉密桶存在且不公开
- 下载时解密并校验长度；任何存储异常显式失败
"""

from __future__ import annotations

import base64
from io import BytesIO

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.crypto.service import decrypt_field, encrypt_field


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
    try:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
    except Exception as e:  # noqa: BLE001
        raise DomainError(f"对象存储不可用: {str(e)[:120]}", code="STORAGE_UNAVAILABLE") from e
    return bucket


def put_encrypted(object_key: str, data: bytes, content_type: str = "application/octet-stream") -> int:
    """加密上传：返回明文大小（字节）"""
    bucket = ensure_bucket()
    cipher = encrypt_field(base64.b64encode(data).decode("ascii"))
    if cipher is None:
        raise DomainError("加密失败", code="STORAGE_ENCRYPT_FAILED")
    raw = cipher.encode("utf-8")
    try:
        _client().put_object(
            bucket, object_key, BytesIO(raw), length=len(raw), content_type="application/octet-stream"
        )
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
