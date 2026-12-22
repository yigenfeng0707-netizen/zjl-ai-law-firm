"""加密与脱敏层单元测试（SPEC 1.5）"""

import pytest

pytestmark = pytest.mark.unit

from backend.app.crypto.service import (  # noqa: E402
    assert_not_secret_to_public,
    classify_text,
    decrypt_field,
    desensitize,
    encrypt_field,
    mask_email,
    mask_id_card,
    mask_name,
    mask_phone,
    sanitize_for_log,
)


class TestFieldEncryption:
    def test_roundtrip(self):
        plaintext = "张三 110101199001011234"
        cipher = encrypt_field(plaintext)
        assert cipher != plaintext
        assert decrypt_field(cipher) == plaintext

    def test_none_passthrough(self):
        assert encrypt_field(None) is None
        assert decrypt_field(None) is None

    def test_ciphertext_contains_no_plaintext(self):
        secret = "SKY-COMPANY-CONFIDENTIAL-1234567890"
        cipher = encrypt_field(secret)
        for chunk in (secret, secret[:10], secret[-6:]):
            assert chunk not in cipher, "密文不得包含明文片段"

    def test_key_rotation_decrypts_old(self):
        """轮换主密钥后旧密文仍可解密"""
        from cryptography.fernet import Fernet

        from backend.app.crypto.service import encrypt_field, decrypt_field, key_manager

        old_cipher = encrypt_field("legacy-data")
        key_manager.rotate(Fernet.generate_key().decode())
        assert decrypt_field(old_cipher) == "legacy-data"


class TestMasking:
    def test_id_card(self):
        assert mask_id_card("110101199001011234") == "1101**********1234"

    def test_phone(self):
        assert mask_phone("13812345678") == "138****5678"

    def test_email(self):
        assert mask_email("zhangsan@lawfirm.cn") == "z***@lawfirm.cn"

    def test_name(self):
        assert mask_name("张三") == "张*"
        assert mask_name("欧阳娜娜") == "欧**娜"


class TestDesensitize:
    def test_free_text(self):
        text = "客户李四，身份证110101199001011234，电话13812345678，邮箱lisi@x.com"
        out = desensitize(text)
        assert "110101199001011234" not in out
        assert "13812345678" not in out
        assert "lisi@x.com" not in out

    def test_recursive_log_payload(self):
        payload = {"user": "王五", "contact": {"phone": "13900001111"}, "notes": ["卡号6222021234567890123"]}
        out = sanitize_for_log(payload)
        assert "13900001111" not in str(out)
        assert "6222021234567890123" not in str(out)


class TestDataLevel:
    def test_secret_blocked_from_public_llm(self):
        with pytest.raises(Exception, match="公域"):
            assert_not_secret_to_public("secret", "public_llm")

    def test_public_allowed(self):
        assert_not_secret_to_public("public", "public_llm")  # 不抛异常

    def test_classify_secret(self):
        assert classify_text("身份证 110101199001011234") == "secret"

    def test_classify_internal(self):
        assert classify_text("电话 13812345678") == "internal"

    def test_classify_public(self):
        assert classify_text("合同版本 v2") == "public"


class TestDisclaimer:
    def test_ai_output_stamped(self):
        from backend.app.disclaimer import DISCLAIMER, stamp_disclaimer

        out = stamp_disclaimer("系统建议：补充违约条款。")
        assert DISCLAIMER in out

    def test_idempotent(self):
        from backend.app.disclaimer import stamp_disclaimer

        once = stamp_disclaimer("系统建议：补充违约条款。")
        twice = stamp_disclaimer(once)
        assert once == twice

    def test_banned_phrases_detected(self):
        from backend.app.disclaimer import check_banned_phrases

        assert "胜诉保障" in check_banned_phrases("我们提供胜诉保障服务")
        assert check_banned_phrases("正常法律分析文本") == []
