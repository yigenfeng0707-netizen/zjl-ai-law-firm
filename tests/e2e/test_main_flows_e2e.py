"""R3-05 Playwright 浏览器 E2E（≥5 主链路）+ 弱网重试 / 未绑定空态健壮性验证

隔离设计：
- 独立临时 SQLite 库 + 独立 MinIO 容器（随机空闲端口）+ 独立 uvicorn / vite preview 端口
- OCR 上传链路用内嵌文本层 PDF（pypdfium2 真实解析，无需系统 OCR 二进制），保证 CI 稳定无 flaky
- E2E_REQUIRED=1（CI 门禁）时，任何环境/启动失败均硬失败而非 skip
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, expect, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
ARTIFACT_DIR = ROOT / "quality" / "reports" / "e2e"
PWD = "E2ePassword123!"
FINAL_BODY = "致相关方：关于房屋租赁合同纠纷的律师函终审正文，落款紫荆莲AI律所。"
PDF_TEXT_LINES = ["Lease Contract Amount 12000 yuan", "Date 2026-07-01"]

_BOOTSTRAP = r"""
import hashlib, json, os
from datetime import datetime, timezone
from decimal import Decimal

from backend.app.db.session import Base, engine, get_session_sync
from backend.app.core.utils import gen_id
from backend.app.models import (
    Case, CaseDocument, CaseMember, Client, ClientPortalAccount, DataLevel,
    DocumentVersion, DocumentWorkspace, Notification, PaymentOrder, Role, User, UserRole,
)
from backend.app.rbac.service import seed_rbac
from backend.app.security.login_service import hash_password

Base.metadata.create_all(engine)
db = get_session_sync()
try:
    seed_rbac(db)
    pwd = hash_password(os.environ["E2E_USER_PWD"])

    def mk_user(name, role_code, review=None):
        u = User(username=name, email=f"{name}@e2e.local", password_hash=pwd, review_status=review, is_active=True)
        db.add(u)
        db.flush()
        role = db.query(Role).filter(Role.code == role_code).one()
        db.add(UserRole(user_id=u.id, role_id=role.id))
        return u

    lawyer = mk_user("e2e_lawyer", "lawyer", "approved")
    cust = mk_user("e2e_client", "client")
    unbound = mk_user("e2e_unbound", "client")

    cl_a = Client(name_encrypted="enc-a", level="secret")
    cl_b = Client(name_encrypted="enc-b", level="secret")
    db.add_all([cl_a, cl_b])
    db.flush()

    ca = Case(case_no="ZJL-E2E-00001", title="E2E 房屋租赁合同纠纷", client_id=cl_a.id, status="lawyer_review")
    cb = Case(case_no="ZJL-E2E-00002", title="他人案件-不应出现在客户甲门户", client_id=cl_b.id, status="drafting")
    db.add_all([ca, cb])
    db.flush()

    db.add(CaseMember(case_id=ca.id, user_id=lawyer.id, role_in_case="承办律师", can_read=True, can_write=True, can_approve=True))

    final_sha = hashlib.sha256("致相关方：关于房屋租赁合同纠纷的律师函终审正文，落款紫荆莲AI律所。".encode()).hexdigest()
    ws = DocumentWorkspace(
        case_id=ca.id, title="E2E 终审律师函", doc_type="letter",
        content="致相关方：关于房屋租赁合同纠纷的律师函终审正文，落款紫荆莲AI律所。",
        content_sha256=final_sha, status="finalized", version=1,
        final_content_sha256=final_sha, finalized_by=lawyer.id, finalized_at=datetime.now(timezone.utc),
        created_by=lawyer.id,
    )
    draft_ws = DocumentWorkspace(
        case_id=ca.id, title="E2E 客户不可见草稿", doc_type="letter",
        content="内部草稿绝密", content_sha256=hashlib.sha256("内部草稿绝密".encode()).hexdigest(),
        status="draft", version=1, created_by=lawyer.id,
    )
    db.add_all([ws, draft_ws])
    db.flush()
    db.add(DocumentVersion(workspace_id=ws.id, version=1, content=ws.content, content_sha256=final_sha, created_by=lawyer.id))

    other_doc = CaseDocument(
        case_id=cb.id, filename="other_secret.pdf", object_key=f"cases/{cb.id}/other.pdf",
        content_type="application/pdf", size_bytes=10, level=DataLevel.SECRET, summary=None,
    )
    db.add(other_doc)
    db.add(PaymentOrder(
        order_no="PAY-E2E-0001", case_id=ca.id, client_id=cl_a.id,
        subject="E2E律师服务费", amount=Decimal("8800.00"), status="success",
    ))
    db.add(Notification(
        recipient_id=lawyer.id, type="pending_review", title="E2E待审通知",
        body="您有一条案件进入律师终审", dedup_key="e2e-seed-ntf-1",
    ))
    db.add(ClientPortalAccount(user_id=cust.id, client_id=cl_a.id, created_by=lawyer.id))
    db.commit()
    print("E2E_IDS=" + json.dumps({
        "case_id": ca.id, "other_case_id": cb.id, "other_doc_id": other_doc.id,
        "ws_final_id": ws.id,
    }))
finally:
    db.close()
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_tcp(port: int, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.4)
    return False


def _wait_http(url: str, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=3.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                r = client.get(url)
                if r.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    return False


def _fail_or_skip(reason: str):
    if os.environ.get("E2E_REQUIRED") == "1":
        raise RuntimeError(f"E2E_REQUIRED=1，环境不满足不可 skip：{reason}")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def live_env(tmp_path_factory):
    docker_bin = shutil.which("docker")
    if not docker_bin:
        _fail_or_skip("未找到 docker CLI（无法启动隔离 MinIO 容器）")

    work = tmp_path_factory.mktemp("e2e_env")
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    db_path = work / "e2e.db"

    # 1) 独立 MinIO 容器
    minio_port = _free_port()
    minio_name = f"zjl-e2e-minio-{os.getpid()}"
    minio_image = os.environ.get("E2E_MINIO_IMAGE", "bitnamilegacy/minio:2024.9.22")
    r = subprocess.run(
        [
            docker_bin,
            "run",
            "-d",
            "--name",
            minio_name,
            "-p",
            f"127.0.0.1:{minio_port}:9000",
            "-e",
            "MINIO_ROOT_USER=minioadmin",
            "-e",
            "MINIO_ROOT_PASSWORD=minioadmin123",
            "-e",
            "MINIO_DEFAULT_BUCKETS=zjl-secure",
            minio_image,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if r.returncode != 0 or not _wait_tcp(minio_port, 90):
        subprocess.run([docker_bin, "logs", minio_name], capture_output=True, text=True)
        subprocess.run([docker_bin, "rm", "-f", minio_name], capture_output=True)
        _fail_or_skip(f"MinIO 容器启动失败：{r.stderr[:300]}")

    env = os.environ.copy()
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "TEST_DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "SECRET_KEY": "e2e-secret-key-32-chars-minimum-length!!",
            "MINIO_ENDPOINT": f"127.0.0.1:{minio_port}",
            "MINIO_ACCESS_KEY": "minioadmin",
            "MINIO_SECRET_KEY": "minioadmin123",
            "MINIO_BUCKET_SECURE": "zjl-secure",
            "MINIO_USE_SSL": "false",
            "TEST_USE_FAKE_REDIS": "1",
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "56399",  # 故意使用未监听端口：上传任务走内联降级，不依赖外部 Celery worker
            "REDIS_DB": "15",
            "E2E_USER_PWD": PWD,
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        }
    )

    api_port = _free_port()
    web_port = _free_port()
    procs: list[subprocess.Popen] = []
    api_log_path = ARTIFACT_DIR / "backend_e2e.log"
    web_log_path = ARTIFACT_DIR / "vite_e2e.log"
    log_files = []

    try:
        b = subprocess.run(
            [sys.executable, "-c", _BOOTSTRAP], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120
        )
        if b.returncode != 0 or "E2E_IDS=" not in b.stdout:
            (ARTIFACT_DIR / "bootstrap_error.log").write_text(b.stdout + "\n" + b.stderr, encoding="utf-8")
            raise RuntimeError(f"E2E 种子数据初始化失败：{b.stderr[-1500:]}")
        ids_line = [line for line in b.stdout.splitlines() if line.startswith("E2E_IDS=")][-1]
        ids = json.loads(ids_line.split("=", 1)[1])

        # 2) 启动真实 FastAPI（uvicorn 子进程）
        api_log = open(api_log_path, "w", encoding="utf-8")
        log_files.append(api_log)
        uvicorn_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
                "--no-access-log",
            ],
            cwd=ROOT,
            env=env,
            stdout=api_log,
            stderr=subprocess.STDOUT,
        )
        procs.append(uvicorn_proc)
        api_base = f"http://127.0.0.1:{api_port}"
        if not _wait_http(f"{api_base}/api/v1/health", timeout=90):
            raise RuntimeError(f"E2E 后端未就绪，日志见 {api_log_path}")

        # 3) 构建前端生产包并启动 vite preview（preview 启动时传 E2E_API_TARGET，构建产物不含后端地址）
        node_bin = shutil.which("node")
        npm_bin = shutil.which("npm")
        if not node_bin or not npm_bin:
            raise RuntimeError("未找到 node/npm，无法构建前端")
        if os.environ.get("E2E_SKIP_FRONTEND_BUILD") != "1" or not (FRONTEND / "dist" / "index.html").exists():
            build_err = ""
            for _attempt in range(2):
                rb = subprocess.run(
                    [npm_bin, "run", "build"],
                    cwd=str(FRONTEND),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=240,
                )
                if rb.returncode == 0:
                    build_err = ""
                    break
                build_err = f"rc={rb.returncode}\n{rb.stdout[-2500:]}\n{rb.stderr[-2500:]}"
            if build_err:
                (ARTIFACT_DIR / "frontend_build_error.log").write_text(build_err, encoding="utf-8")
                raise RuntimeError(f"前端构建失败：{build_err[-1500:]}")

        web_env = dict(env, E2E_API_TARGET=api_base)
        web_log = open(web_log_path, "w", encoding="utf-8")
        log_files.append(web_log)
        vite_bin = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
        vite_proc = subprocess.Popen(
            [node_bin, str(vite_bin), "preview", "--host", "127.0.0.1", "--port", str(web_port), "--strictPort"],
            cwd=FRONTEND,
            env=web_env,
            stdout=web_log,
            stderr=subprocess.STDOUT,
        )
        procs.append(vite_proc)
        web_base = f"http://127.0.0.1:{web_port}"
        if not _wait_http(f"{web_base}/login", timeout=60):
            raise RuntimeError("E2E 前端 preview 未就绪")

        # 预置上传 PDF 临时文件
        def make_text_pdf(lines: list[str]) -> bytes:
            content = "BT /F1 14 Tf 50 750 Td 20 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
            objs = [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                f"<< /Length {len(content.encode())} >>\nstream\n{content}\nendstream".encode(),
            ]
            out = bytearray(b"%PDF-1.4\n")
            offsets = []
            for i, body in enumerate(objs, 1):
                offsets.append(len(out))
                out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
            xref = len(out)
            out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
            for off in offsets:
                out += f"{off:010d} 00000 n \n".encode()
            out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
            return bytes(out)

        pdf_file = work / "lease_contract.pdf"
        pdf_file.write_bytes(make_text_pdf(PDF_TEXT_LINES))

        yield {"web": web_base, "api": api_base, "pdf_file": str(pdf_file), **ids}
    finally:
        for p in reversed(procs):
            try:
                p.terminate()
            except Exception:  # noqa: S110
                pass
        for p in procs:
            try:
                p.wait(timeout=10)
            except Exception:  # noqa: S110
                try:
                    p.kill()
                except Exception:  # noqa: S110
                    pass
        subprocess.run([docker_bin, "rm", "-f", minio_name], capture_output=True, timeout=30)
        for fh in log_files:
            try:
                fh.close()
            except Exception:  # noqa: S110
                pass


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        exe = os.environ.get("PLAYWRIGHT_EXECUTABLE_PATH") or None
        if not exe and os.name == "nt":
            local_app = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            shells = sorted(
                local_app.glob("chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"),
                reverse=True,
            )
            candidates = [str(x) for x in shells] + [
                str(local_app / "chromium-1248" / "chrome-win64" / "chrome.exe"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            ]
            for candidate in candidates:
                if Path(candidate).exists():
                    exe = candidate
                    break
        try:
            br = p.chromium.launch(headless=True, executable_path=exe, args=["--no-sandbox", "--disable-gpu"])
        except PlaywrightError as e:
            _fail_or_skip(f"Chromium 启动失败：{str(e)[:300]}")
            return
        yield br
        br.close()


@pytest.fixture()
def page(browser, request):
    context = browser.new_context(viewport={"width": 1440, "height": 960}, accept_downloads=True)
    pg = context.new_page()
    yield pg
    report = getattr(request.node, "rep_call", None)
    if report is not None and report.failed:
        try:
            pg.screenshot(path=str(ARTIFACT_DIR / f"{request.node.name}.png"), full_page=True)
        except Exception:  # noqa: S110
            pass
    context.close()


@pytest.hookimpl(tryfirst=True, wrapper=True)
def pytest_runtest_makereport(item, call):  # noqa: ARG001 标准 pytest 钩子
    rep = yield
    setattr(item, f"rep_{rep.when}", rep)
    return rep


def login_ui(pg: Page, web: str, username: str, expected_suffix: str) -> None:
    pg.context.clear_cookies()
    pg.goto(f"{web}/login")
    pg.get_by_label("用户名 / 邮箱").fill(username)
    pg.get_by_label("密码", exact=True).fill(PWD)
    pg.get_by_role("button", name="登录", exact=True).click()
    expect(pg).to_have_url(re.compile(rf"{re.escape(expected_suffix)}(?:\?.*)?$"), timeout=20000)


def expect_download_ok(pg: Page, trigger, timeout: int = 45000):
    """等待真实浏览器下载并校验完整性；超时时带出页面 alert / console / pageerror，便于区分接口报错与浏览器未触发。"""
    console_errors: list[str] = []
    page_errors: list[str] = []

    def _on_console(msg) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    def _on_pageerror(err) -> None:
        page_errors.append(str(err))

    pg.on("console", _on_console)
    pg.on("pageerror", _on_pageerror)
    try:
        with pg.expect_download(timeout=timeout) as dl_info:
            trigger()
        dl = dl_info.value
        failure = dl.failure()
        assert failure is None, f"浏览器报告下载失败：{failure}（suggested={dl.suggested_filename}）"
        saved = dl.path()
        assert saved and Path(saved).stat().st_size > 0, "下载文件为空或不存在"
        return dl
    except PlaywrightTimeoutError as exc:
        alerts = pg.locator('[role="alert"]').all_inner_texts()
        raise AssertionError(
            f"下载事件超时（{timeout}ms）：alerts={alerts!r}, "
            f"console_errors={console_errors[-5:]!r}, page_errors={page_errors[-5:]!r}"
        ) from exc
    finally:
        pg.remove_listener("console", _on_console)
        pg.remove_listener("pageerror", _on_pageerror)


class TestMainFlowsE2E:
    def test_01_auth_guard_login_keyboard_focus_and_logout(self, page, live_env):
        page.goto(f"{live_env['web']}/cases")
        expect(page).to_have_url(re.compile(r"/login$"), timeout=15000)

        # 标签关联 + 键盘焦点可见样式
        assert page.locator('label[for="login-username"]').count() == 1
        assert page.locator('label[for="login-password"]').count() == 1
        user_input = page.get_by_label("用户名 / 邮箱")
        user_input.focus()
        outline = user_input.evaluate("el => getComputedStyle(el).outlineStyle")
        assert outline != "none", "键盘/焦点 outline 不可见"

        login_ui(page, live_env["web"], "e2e_lawyer", "/cases")
        expect(page.get_by_role("link", name="材料入卷")).to_be_visible()

        page.get_by_role("button", name="退出", exact=True).click()
        expect(page).to_have_url(re.compile(r"/login$"), timeout=15000)

    def test_02_upload_pdf_intake_progress_structured_download_and_forbidden(self, page, live_env):
        login_ui(page, live_env["web"], "e2e_lawyer", "/cases")
        cid = live_env["case_id"]
        page.goto(f"{live_env['web']}/cases/{cid}/evidence")
        expect(page.get_by_role("heading", name="案件材料上传入卷")).to_be_visible()

        page.set_input_files("#evidence-file", live_env["pdf_file"])
        page.get_by_label("证据名称（可选，默认同文件名）").fill("E2E 租赁合同 PDF")
        page.get_by_role("button", name="上传并入卷").click()

        card = page.locator('[data-testid="evidence-card"]').filter(has_text="E2E 租赁合同 PDF").first
        expect(card).to_be_visible(timeout=30000)
        expect(card.get_by_text("已入卷", exact=True)).to_be_visible(timeout=20000)
        expect(card).to_contain_text("100%")
        expect(card).to_contain_text("2026-07-01")
        card.locator("summary").click()
        expect(card).to_contain_text("Lease Contract")

        dl = expect_download_ok(page, lambda: card.get_by_role("button", name="下载原件").click())
        assert dl.suggested_filename.endswith(".pdf")
        assert Path(dl.path()).read_bytes().startswith(b"%PDF")

        # 浏览器已登录会话下越权下载他人案件原件与访问他人内部详情
        other_dl = page.request.get(
            f"{live_env['api']}/api/v1/cases/{live_env['other_case_id']}/documents/{live_env['other_doc_id']}/download"
        )
        assert other_dl.status == 403
        assert page.request.get(f"{live_env['api']}/api/v1/workbench/cases/{live_env['other_case_id']}").status == 403

    def test_03_doc_workbench_create_edit_annotate_finalize_export(self, page, live_env):
        login_ui(page, live_env["web"], "e2e_lawyer", "/cases")
        cid = live_env["case_id"]
        page.goto(f"{live_env['web']}/doc-workbench?case_id={cid}")
        expect(page.get_by_role("heading", name="文书工作台")).to_be_visible()

        # 新建工作稿
        create_card = page.locator("div.card", has=page.get_by_role("heading", name=re.compile("^新建文书工作稿")))
        create_card.locator('input[placeholder^="文书标题"]').fill("E2E 民事答辩状")
        create_card.locator("textarea").fill("初始答辩意见段落")
        create_card.get_by_role("button", name="新建工作稿").click()
        expect(page.get_by_text(re.compile("已创建工作稿《E2E 民事答辩状》"))).to_be_visible(timeout=15000)

        editor_card = page.locator("div.card", has=page.get_by_role("heading", name=re.compile("^在线编辑")))
        textarea = editor_card.locator("textarea").first
        expect(textarea).to_have_value("初始答辩意见段落", timeout=15000)
        textarea.fill("E2E 修改后的答辩意见正文：被告已按约履行租金支付义务。")
        editor_card.get_by_role("button", name="保存改稿").click()
        expect(page.get_by_text("已保存为 v2", exact=True)).to_be_visible(timeout=15000)

        # 添加批注
        anno_card = page.locator("div.card", has=page.get_by_role("heading", name=re.compile("^批注（")))
        anno_card.locator('textarea[placeholder="批注内容"]').fill("请复核已付租金金额")
        anno_card.get_by_role("button", name="添加批注").click()
        expect(anno_card.get_by_text("请复核已付租金金额").first).to_be_visible(timeout=15000)

        # 版本对比（默认 fromV=1 / toV=2）
        page.get_by_role("button", name="生成 diff").click()
        expect(page.locator("pre").filter(has_text="已按约履行").first).to_be_visible(timeout=15000)

        # 终审绑定哈希 + 导出
        page.get_by_label(re.compile("我已核对文书内容与引用依据")).check()
        page.get_by_role("button", name="确认终审并绑定哈希").click()
        expect(page.get_by_text("终审哈希绑定有效")).to_be_visible(timeout=15000)

        dl = expect_download_ok(page, lambda: page.get_by_role("button", name="导出当前稿").click())
        assert dl.suggested_filename.endswith(".txt")

    def test_04_notifications_unread_and_mark_all_read(self, page, live_env):
        login_ui(page, live_env["web"], "e2e_lawyer", "/cases")
        page.goto(f"{live_env['web']}/notifications")
        expect(page.get_by_role("heading", name="通知中心")).to_be_visible()
        expect(page.get_by_text("E2E待审通知")).to_be_visible(timeout=15000)

        badge = page.locator("h1 .badge")
        expect(badge).not_to_contain_text("未读 0")
        page.get_by_role("button", name="全部标为已读").click()
        expect(badge).to_contain_text("未读 0", timeout=15000)

    def test_05_client_portal_isolated_progress_docs_payments(self, page, live_env):
        login_ui(page, live_env["web"], "e2e_client", "/portal")
        expect(page.locator("h1")).to_contain_text("客户门户")
        expect(page.get_by_role("link", name="案件列表")).to_have_count(0)

        detail = page.get_by_test_id("portal-case-detail")
        expect(detail).to_contain_text("E2E 房屋租赁合同纠纷")
        expect(detail).to_contain_text("律师终审")
        expect(detail.get_by_text("E2E 终审律师函")).to_be_visible(timeout=15000)
        expect(page.get_by_text("E2E 客户不可见草稿")).to_have_count(0)
        expect(page.get_by_text("他人案件-不应出现在客户甲门户")).to_have_count(0)

        doc_row = detail.locator("div.row").filter(has=page.get_by_text("E2E 终审律师函", exact=True))
        doc_row.get_by_role("button", name="在线查看").click()
        expect(page.locator('section[aria-label="终审文书预览"]')).to_contain_text(FINAL_BODY)

        dl = expect_download_ok(page, lambda: doc_row.get_by_role("button", name="下载", exact=True).click())
        content = Path(dl.path()).read_text(encoding="utf-8")
        assert "终审正文" in content and "终审版本" in content

        expect(detail).to_contain_text("E2E律师服务费")
        expect(detail).to_contain_text("8800.00")
        assert page.request.get(f"{live_env['api']}/api/v1/portal/cases/{live_env['other_case_id']}").status == 404

    def test_06_client_unbound_empty_state_and_weak_network_retry(self, page, live_env):
        # 未绑定门户账号的客户看到清晰引导而非报错或白屏
        login_ui(page, live_env["web"], "e2e_unbound", "/portal")
        expect(page.get_by_test_id("portal-unbound")).to_be_visible(timeout=15000)

        # 已绑定客户在前 2 次请求网络中断时依靠 GET 自动重试恢复
        context = page.context
        login_ui(page, live_env["web"], "e2e_client", "/portal")
        state = {"fails": 0}

        def _flaky(route):
            if route.request.method == "GET" and state["fails"] < 2:
                state["fails"] += 1
                route.abort("failed")
            else:
                route.continue_()

        context.route("**/api/v1/portal/cases", _flaky)
        page.reload()
        detail = page.get_by_test_id("portal-case-detail")
        expect(detail).to_contain_text("E2E 房屋租赁合同纠纷", timeout=20000)
        assert state["fails"] == 2, "应真实经历 2 次网络失败后重试成功"
        expect(page.get_by_role("alert")).to_have_count(0)

    def test_07_download_disposition_variants_and_error_surface(self, page, live_env):
        """覆盖 Content-Disposition 大小写/普通 filename 解析，以及接口失败时前端透传 detail 错误提示。"""
        login_ui(page, live_env["web"], "e2e_lawyer", "/cases")
        page.goto(f"{live_env['web']}/cases/{live_env['case_id']}/evidence")
        expect(page.get_by_role("heading", name="案件材料上传入卷")).to_be_visible()

        card = page.locator('[data-testid="evidence-card"]').filter(has_text="E2E 租赁合同 PDF").first
        expect(card).to_be_visible(timeout=20000)
        btn = card.get_by_role("button", name="下载原件")
        state = {"mode": "lower_utf8"}
        payload = b"%PDF-1.4 disposition variant payload"

        def _mock_download(route):
            mode = state["mode"]
            if mode == "error":
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps({"detail": "MinIO 临时不可用-诊断探针"}),
                )
            elif mode == "lower_utf8":
                route.fulfill(
                    status=200,
                    headers={"Content-Disposition": "attachment; filename*=utf-8''%E5%B0%8F%E5%86%99.pdf"},
                    body=payload,
                )
            else:
                route.fulfill(
                    status=200,
                    headers={"Content-Disposition": 'attachment; filename="plain_export.pdf"'},
                    body=payload,
                )

        page.context.route("**/api/v1/cases/*/documents/*/download", _mock_download)
        try:
            dl1 = expect_download_ok(page, lambda: btn.click())
            assert dl1.suggested_filename == "小写.pdf"
            assert Path(dl1.path()).read_bytes() == payload

            state["mode"] = "plain"
            dl2 = expect_download_ok(page, lambda: btn.click())
            assert dl2.suggested_filename == "plain_export.pdf"

            state["mode"] = "error"
            btn.click()
            expect(page.locator('[role="alert"]').filter(has_text="MinIO 临时不可用-诊断探针")).to_be_visible(
                timeout=10000
            )
        finally:
            page.context.unroute("**/api/v1/cases/*/documents/*/download", _mock_download)
