"""D0-05 仓库密钥/交付包卫生与 D0-07 离线审计锚定无库验签 + 复盘模板回归测试"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from backend.app.audit.service import write_audit

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_repo_tracked_files_env_and_secret_hygiene():
    files = subprocess.check_output(["git", "ls-files"], cwd=REPO_ROOT, text=True).splitlines()
    env_bad = [f for f in files if Path(f).name.startswith(".env") and Path(f).name != ".env.example"]
    assert env_bad == []

    import re

    pats = [re.compile(r"sk-[A-Za-z0-9]{16,}"), re.compile(r"pk-[a-f0-9]{20,}")]
    hits: list[dict] = []
    for rel in files:
        p = REPO_ROOT / rel
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if b"\x00" in raw[:8192]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        for pat in pats:
            for m in pat.finditer(text):
                hits.append({"file": rel, "prefix": m.group(0)[:8]})
    assert hits == [], f"跟踪文件疑似真实密钥: {hits}"


def test_delivery_bundle_excludes_env_except_template(tmp_path):
    from scripts.build_delivery_bundle import build_bundle

    zip_path = tmp_path / "delivery.zip"
    info = build_bundle(zip_path, include_dist=False)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        bad = [n for n in names if Path(n).name.startswith(".env") and Path(n).name != ".env.example"]
        assert bad == []
        assert ".env.example" in names
        assert info["file_count"] == len([n for n in names if n not in ("MANIFEST.sha256", "BUNDLE_INFO.json")])


def test_offline_anchor_cli_no_db_verify_and_tamper_exit_codes(db, tmp_path):
    """真实子进程验证：create 退出码 0；无 DB 连接环境下 verify 正常退出 0、篡改退出 1"""
    for i in range(3):
        write_audit(db, action=f"ANCHOR_CLI_TEST_{i}", actor_id="usr_anchor", resource_type="test", detail={"i": i})
    db.commit()

    env = dict(os.environ)
    env["SECRET_KEY"] = "unit-test-secret-key-32-chars-minimum!!"
    # 指向不存在的数据库地址，证明离线 verify 完全不需要也不访问数据库
    env["DATABASE_URL"] = "postgresql+psycopg://nobody:nopass@127.0.0.1:1/nonexistent"
    env["TEST_DATABASE_URL"] = "sqlite:///" + str(tmp_path / "cli_test.db").replace("\\", "/")

    # 1) create 在测试库退出码 0（create 显式使用临时 SQLite 测试库文件）
    create_env = {**env}

    # 直接在当前进程 db 会话先 create 生成文件（同时单测覆盖 create_anchor 逻辑），
    # 再用 CLI 子进程在无库环境离线 verify；另用 CLI 子进程在隔离临时库实测 create。
    from backend.app.audit.anchor import create_anchor

    anchor = create_anchor(db, out_dir=tmp_path)
    anchor_file = Path(anchor["_file"])
    assert anchor_file.exists() and anchor["chain_intact"] is True

    ok_run = subprocess.run(
        [sys.executable, "-m", "backend.app.audit.anchor", "verify", str(anchor_file)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ok_run.returncode == 0, f"stdout={ok_run.stdout}\nstderr={ok_run.stderr}"
    out = json.loads(ok_run.stdout)
    assert out["valid"] is True and out["db_record_match"] is None and out["db_chain_intact"] is None

    # 2) 篡改 anchor_sha256 1 个字符 → 退出码 1
    data = json.loads(anchor_file.read_text(encoding="utf-8"))
    h = data["anchor_sha256"]
    data["anchor_sha256"] = ("0" if h[0] != "0" else "1") + h[1:]
    tampered_hash_file = tmp_path / "tampered_hash.json"
    tampered_hash_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    th = subprocess.run(
        [sys.executable, "-m", "backend.app.audit.anchor", "verify", str(tampered_hash_file)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert th.returncode == 1, th.stdout
    assert json.loads(th.stdout)["valid"] is False

    # 3) 篡改 signature 1 个字符 → 退出码 1
    data = json.loads(anchor_file.read_text(encoding="utf-8"))
    s = data["signature"]
    data["signature"] = ("0" if s[0] != "0" else "1") + s[1:]
    tampered_sig_file = tmp_path / "tampered_sig.json"
    tampered_sig_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    ts = subprocess.run(
        [sys.executable, "-m", "backend.app.audit.anchor", "verify", str(tampered_sig_file)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ts.returncode == 1 and json.loads(ts.stdout)["valid"] is False

    # 4) CLI create 在独立临时 SQLite 库退出码 0
    code = (
        "import backend.app.models; from backend.app.db.session import Base, engine, SessionLocal; "
        "from backend.app.audit.service import write_audit; "
        "Base.metadata.create_all(engine); s=SessionLocal(); "
        "write_audit(s, action='CLI_CREATE_TEST', resource_type='test'); s.commit(); s.close()"
    )
    init_run = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, env=create_env, capture_output=True, text=True, timeout=60
    )
    assert init_run.returncode == 0, init_run.stderr
    cli_out_dir = tmp_path / "cli_anchors"
    c_run = subprocess.run(
        [sys.executable, "-m", "backend.app.audit.anchor", "create", "--out-dir", str(cli_out_dir)],
        cwd=REPO_ROOT,
        env=create_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert c_run.returncode == 0, f"stdout={c_run.stdout}\nstderr={c_run.stderr}"
    assert json.loads(c_run.stdout)["chain_intact"] is True


def test_postmortem_template_fields():
    p = REPO_ROOT / "ops/postmortems/TEMPLATE.md"
    assert p.exists()
    text = p.read_text(encoding="utf-8")
    for token in (
        "事件 ID",
        "事件等级",
        "时间线",
        "影响面",
        "根因",
        "恢复动作",
        "Owner",
        "截止日期",
        "复盘确认与签字",
        "签字",
    ):
        assert token in text, f"复盘模板缺少字段: {token}"
