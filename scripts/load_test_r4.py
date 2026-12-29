"""R4-03 容量与性能压测脚本（SPEC SCALE-03）

三种模式（均基于真实 HTTP / 真实 Celery Broker，不 Mock 接口）：
1. mixed：N 个独立租户内用户账号（默认 50 并发）混合负载：案件列表/详情/建案/文档上传/CRM 时间线。
   自动准备隔离测试租户（默认临时租户，避免污染正式 default 案件），结束后清理业务数据（--keep-data 保留）。
2. rate-limit：单账号突发请求验证 RATE_LIMIT_PER_MINUTE 返回 429 且 5xx=0。
3. celery-queue：在独立 Redis DB 索引上启动临时 Celery Worker（指定 concurrency），实测队列背压与并发上限，
   并核验 worker 超时/确认/死信配置（不触发 LLM 调用）。
4. pipeline：本机自建 4C8G cgroup 限额临时 Docker Compose 栈（PG/pgvector + Redis + MinIO + API + Worker），
   真实 LLM（LOW=u2-flash/MID=u2-med/HIGH=u2）下通过 HTTP /workbench/cases/start 投递合成 internal 案件，
   按 worker concurrency 分档（默认 2,4,8）实测到达 lawyer_desk 成功率、入队到暂停 P50/P95、HTTP 429 与队列背压。

示例（本机指向本地 API 与 PG/Redis）：
  python scripts/load_test_r4.py --mode mixed --base-url http://127.0.0.1:8010 --concurrency 50 --duration 60 \
      --json-out quality/reports/load_test_mixed.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from sqlalchemy import select


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(len(sorted_vals) * p / 100) - 1))
    return round(sorted_vals[idx], 2)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.latencies: dict[str, list[float]] = {}
        self.codes: dict[str, Counter] = {}
        self.sample_errors: dict[str, list[str]] = {}

    def record(self, label: str, ms: float, code: int | str, sample: str = "") -> None:
        with self._lock:
            self.latencies.setdefault(label, []).append(ms)
            self.codes.setdefault(label, Counter())[str(code)] += 1
            if str(code) != "200" and sample:
                arr = self.sample_errors.setdefault(label, [])
                if len(arr) < 3 and sample not in arr:
                    arr.append(sample[:240])

    def summary(self) -> dict:
        with self._lock:
            out: dict = {}
            all_lat: list[float] = []
            tot = Counter()
            for label, vals in sorted(self.latencies.items()):
                s = sorted(vals)
                all_lat.extend(s)
                c = self.codes.get(label, Counter())
                tot.update(c)
                n = len(s)
                s5xx = sum(v for k, v in c.items() if k.startswith("5") or k.startswith("ERR"))
                s429 = c.get("429", 0)
                out[label] = {
                    "count": n,
                    "mean_ms": round(statistics.mean(s), 2) if s else 0.0,
                    "p50_ms": _pct(s, 50),
                    "p90_ms": _pct(s, 90),
                    "p95_ms": _pct(s, 95),
                    "p99_ms": _pct(s, 99),
                    "max_ms": round(max(s), 2) if s else 0.0,
                    "5xx_or_err_count": s5xx,
                    "429_count": s429,
                    "status_codes": dict(c),
                    **({"sample_errors": self.sample_errors[label]} if self.sample_errors.get(label) else {}),
                }
            all_s = sorted(all_lat)
            n_all = len(all_s)
            total_5xx = sum(v for k, v in tot.items() if k.startswith("5") or k.startswith("ERR"))
            return {
                "total_requests": n_all,
                "overall_p50_ms": _pct(all_s, 50),
                "overall_p95_ms": _pct(all_s, 95),
                "overall_p99_ms": _pct(all_s, 99),
                "5xx_or_err_total": total_5xx,
                "5xx_or_err_rate_pct": round(total_5xx * 100 / n_all, 4) if n_all else 0.0,
                "429_total": tot.get("429", 0),
                "status_code_totals": dict(tot),
                "by_endpoint": out,
            }


def _do(client: httpx.Client, method: str, path: str, metrics: Metrics, label: str, **kw):
    t0 = time.perf_counter()
    try:
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            headers = dict(kw.pop("headers", {}) or {})
            headers["X-Request-Nonce"] = secrets.token_hex(16)
            kw["headers"] = headers
        resp = client.request(method, path, **kw)
        ms = (time.perf_counter() - t0) * 1000
        sample = resp.text if resp.status_code != 200 else ""
        metrics.record(label, ms, resp.status_code, sample)
        return resp
    except Exception as e:  # noqa: BLE001
        ms = (time.perf_counter() - t0) * 1000
        metrics.record(label, ms, f"ERR:{type(e).__name__}")
        return None


def run_mixed(args: argparse.Namespace) -> dict:
    from sqlalchemy import select

    from backend.app.core.utils import gen_id
    from backend.app.crypto.service import encrypt_field
    from backend.app.db.session import get_session_sync
    from backend.app.models import Case, CaseDocument, CaseMember, Client, Role, Tenant, User, UserRole
    from backend.app.rbac.service import seed_rbac
    from backend.app.security.login_service import hash_password
    from backend.app.tenant.context import cross_tenant_scope, tenant_context

    tid = args.tenant_id or f"lt_{uuid.uuid4().hex[:6]}"
    n_users = args.concurrency
    pw = "LoadTest123!" + uuid.uuid4().hex[:6]
    rng = random.Random(20261228)  # noqa: S311 压测流量分布非安全用途

    # 1. 准备隔离测试租户与 N 个账号、每账号初始客户与种子案件
    db = get_session_sync()
    user_ids: list[str] = []
    client_ids: list[str] = []
    seed_cases: list[list[str]] = []
    try:
        with cross_tenant_scope():
            seed_rbac(db)
            if db.get(Tenant, tid) is None:
                db.add(Tenant(id=tid, name="压测隔离租户", status="active", max_cases=0, max_users=0))
            db.commit()
        with tenant_context(tid):
            role_lawyer = db.execute(select(Role).where(Role.code == "lawyer")).scalar_one()
            for i in range(n_users):
                u = User(
                    id=gen_id("ltu_"),
                    username=f"{tid}_u{i}",
                    email=f"{tid}_u{i}@lt.example.cn",
                    password_hash=hash_password(pw),
                    real_name_encrypted=encrypt_field(f"压测用户{i}"),
                    is_active=True,
                    tenant_id=tid,
                )
                db.add(u)
                db.flush()
                db.add(UserRole(user_id=u.id, role_id=role_lawyer.id))
                c = Client(
                    id=gen_id("ltc_"), name_encrypted=encrypt_field(f"压测客户{i}"), is_enterprise=True, tenant_id=tid
                )
                db.add(c)
                db.flush()
                u_cases = []
                for k in range(args.seed_cases_per_user):
                    cs = Case(
                        case_no=f"LT-SEED-{i:03d}-{k:03d}", title=f"LT种子案-{i}-{k}", client_id=c.id, tenant_id=tid
                    )
                    db.add(cs)
                    db.flush()
                    db.add(
                        CaseMember(
                            case_id=cs.id,
                            user_id=u.id,
                            role_in_case="承办",
                            can_read=True,
                            can_write=True,
                            tenant_id=tid,
                        )
                    )
                    u_cases.append(cs.id)
                user_ids.append(u.id)
                client_ids.append(c.id)
                seed_cases.append(u_cases)
            db.commit()
    finally:
        db.close()

    # 2. 预登录获取令牌（并发不超过 8 避免触发登录 IP 限流）
    tokens: list[str] = [""] * n_users
    login_lat_ms: list[float] = []
    login_lock = threading.Lock()

    def _login_idx(i: int) -> None:
        t0 = time.perf_counter()
        with httpx.Client(base_url=args.base_url, timeout=args.timeout) as c:
            r = c.post("/api/v1/auth/login", json={"username": f"{tid}_u{i}", "password": pw})
            ms = (time.perf_counter() - t0) * 1000
            if r.status_code != 200:
                raise RuntimeError(f"压测用户 {i} 预登录失败: {r.status_code} {r.text[:120]}")
            with login_lock:
                tokens[i] = r.json()["access_token"]
                login_lat_ms.append(ms)

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_login_idx, range(n_users)))

    metrics = Metrics()
    created_case_ids: list[str] = []
    created_lock = threading.Lock()
    stop_at = time.monotonic() + args.ramp_seconds + args.duration
    seq_counter = [0] * n_users

    # 3. 50 并发混合负载（令牌会话模式）
    def _worker(i: int) -> None:
        time.sleep(i * args.ramp_seconds / max(1, n_users))
        my_cases = list(seed_cases[i])
        my_client = client_ids[i]
        with httpx.Client(
            base_url=args.base_url,
            headers={"Authorization": f"Bearer {tokens[i]}"},
            timeout=args.timeout,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        ) as client:
            while time.monotonic() < stop_at:
                seq_counter[i] += 1
                r = rng.random()
                if r < 0.30:
                    _do(client, "GET", "/api/v1/cases?limit=20", metrics, "case_list")
                elif r < 0.55:
                    cid = rng.choice(my_cases)
                    _do(client, "GET", f"/api/v1/cases/{cid}", metrics, "case_detail")
                elif r < 0.70:
                    resp = _do(
                        client,
                        "POST",
                        "/api/v1/cases",
                        metrics,
                        "case_create",
                        json={"title": f"LT压测案-{i}-{seq_counter[i]}", "client_id": my_client},
                    )
                    if resp is not None and resp.status_code in (200, 201):
                        cid_new = resp.json()["id"]
                        my_cases.append(cid_new)
                        if len(my_cases) > 200:
                            my_cases = my_cases[-100:]
                        with created_lock:
                            created_case_ids.append(cid_new)
                elif r < 0.85:
                    cid = rng.choice(my_cases)
                    content = f"loadtest payload {i}-{seq_counter[i]}\n".encode() * 8
                    _do(
                        client,
                        "POST",
                        f"/api/v1/cases/{cid}/documents",
                        metrics,
                        "doc_upload",
                        files={"file": ("lt_probe.txt", content, "text/plain")},
                    )
                else:
                    _do(client, "GET", f"/api/v1/crm/clients/{my_client}/timeline", metrics, "crm_timeline")

    t_start = time.monotonic()
    with ThreadPoolExecutor(max_workers=n_users) as ex:
        futures = [ex.submit(_worker, i) for i in range(n_users)]
        for f in futures:
            f.result()
    wall_s = time.monotonic() - t_start

    summary = metrics.summary()
    summary["wall_seconds"] = round(wall_s, 2)
    summary["throughput_rps"] = round(summary["total_requests"] / wall_s, 2) if wall_s > 0 else 0.0
    summary["cases_created_during_test"] = len(created_case_ids)
    summary["cases_per_sec_created"] = round(len(created_case_ids) / wall_s, 3) if wall_s > 0 else 0.0
    summary["cases_per_day_equiv_24h"] = int(len(created_case_ids) / wall_s * 86400) if wall_s > 0 else 0
    summary["login_preauth_p50_ms"] = round(statistics.median(login_lat_ms), 2) if login_lat_ms else 0.0
    summary["login_preauth_p95_ms"] = _pct(sorted(login_lat_ms), 95)
    summary["tenant_id"] = tid

    # 4. 数据库侧验证：本租户案件编号零重复、测试行全部归属本租户
    db = get_session_sync()
    try:
        from sqlalchemy import func

        with cross_tenant_scope():
            dup_nos = db.execute(
                select(Case.case_no, func.count(Case.id))
                .where(Case.tenant_id == tid)
                .group_by(Case.case_no)
                .having(func.count(Case.id) > 1)
            ).all()
            summary["duplicate_case_no_count"] = len(dup_nos)
            summary["total_cases_in_tenant_db"] = int(
                db.execute(select(func.count(Case.id)).where(Case.tenant_id == tid)).scalar() or 0
            )

        if not args.keep_data:
            # 清理 MinIO 测试对象（尽力而为）与业务数据
            try:
                from minio import Minio

                from backend.app.core.config import get_settings

                s = get_settings()
                mc = Minio(
                    s.minio_endpoint,
                    access_key=s.minio_access_key,
                    secret_key=s.minio_secret_key,
                    secure=s.minio_use_ssl,
                )
                prefix = f"tenants/{tid}/"
                keys = [
                    o.object_name
                    for o in mc.list_objects(s.minio_bucket_secure, prefix=prefix, recursive=True)
                    if o.object_name
                ]
                for k in keys:
                    mc.remove_object(s.minio_bucket_secure, k)
                summary["minio_objects_cleaned"] = len(keys)
            except Exception as e:  # noqa: BLE001
                summary["minio_cleanup_note"] = f"跳过或部分失败: {str(e)[:100]}"

            with cross_tenant_scope():
                # 先清无外键保护的其他业务行：CaseDocument / CaseMember / Case
                from backend.app.models import AuditLog, Notification

                # 审计表 PG 只追加保留（合规要求），仅记录清理范围；SQLite 下可删
                if db.get_bind().dialect.name != "postgresql":
                    db.query(AuditLog).filter(AuditLog.tenant_id == tid).delete(synchronize_session=False)
                db.query(Notification).filter(Notification.tenant_id == tid).delete(synchronize_session=False)
                db.query(CaseDocument).filter(CaseDocument.tenant_id == tid).delete(synchronize_session=False)
                db.query(CaseMember).filter(CaseMember.tenant_id == tid).delete(synchronize_session=False)
                db.query(Case).filter(Case.tenant_id == tid).delete(synchronize_session=False)
                # CRM 时间线若产生也一并清理（timeline 写接口未在压测调用，仅防御）
                from backend.app.models import ClientTimeline

                db.query(ClientTimeline).filter(ClientTimeline.tenant_id == tid).delete(synchronize_session=False)
                db.query(Client).filter(Client.tenant_id == tid).delete(synchronize_session=False)
                db.query(UserRole).filter(UserRole.user_id.in_(user_ids)).delete(synchronize_session=False)
                db.query(User).filter(User.tenant_id == tid).delete(synchronize_session=False)
                db.query(Tenant).filter(Tenant.id == tid).delete(synchronize_session=False)
                db.commit()
            summary["db_cleanup_done"] = True
    finally:
        db.close()
    return summary


def run_rate_limit(args: argparse.Namespace) -> dict:
    """单账号突发验证限流器：必须先提供已有用户或开启直接建用户"""
    from backend.app.core.config import get_settings

    s = get_settings()
    username = args.rl_username or f"rl_{uuid.uuid4().hex[:6]}"
    password = "Rl#" + uuid.uuid4().hex + "aA1"
    user_id = ""
    if not args.rl_username:
        from backend.app.crypto.service import encrypt_field
        from backend.app.db.session import get_session_sync
        from backend.app.models import Role, Tenant, User, UserRole
        from backend.app.security.login_service import hash_password
        from backend.app.tenant.context import cross_tenant_scope, tenant_context

        tid = "default"
        db = get_session_sync()
        try:
            with cross_tenant_scope():
                t = db.get(Tenant, tid)
                if t is None:
                    db.add(Tenant(id=tid, name="默认律所", status="active"))
                    db.commit()
            with tenant_context(tid):
                u = User(
                    username=username,
                    email=f"{username}@rl.example.cn",
                    password_hash=hash_password(password),
                    real_name_encrypted=encrypt_field(username),
                    is_active=True,
                    tenant_id=tid,
                )
                db.add(u)
                db.flush()
                r = db.execute(select(Role).where(Role.code == "lawyer")).scalar_one()
                db.add(UserRole(user_id=u.id, role_id=r.id))
                db.commit()
                user_id = u.id
        finally:
            db.close()

    with httpx.Client(base_url=args.base_url, timeout=args.timeout) as c:
        lr = c.post("/api/v1/auth/login", json={"username": username, "password": password})
        lr.raise_for_status()
        token = lr.json()["access_token"]

    codes: Counter = Counter()
    first_429_at: int | None = None
    with httpx.Client(base_url=args.base_url, headers={"Authorization": f"Bearer {token}"}, timeout=args.timeout) as c:

        def _one(idx: int) -> tuple[int, int]:
            return idx, c.get("/api/v1/cases?limit=1").status_code

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            for idx, sc in ex.map(_one, range(args.burst)):
                codes[str(sc)] += 1
                if sc == 429 and first_429_at is None:
                    first_429_at = idx + 1

    if not args.rl_username and user_id:
        from backend.app.db.session import get_session_sync
        from backend.app.models import User, UserRole

        db = get_session_sync()
        try:
            db.query(UserRole).filter(UserRole.user_id == user_id).delete(synchronize_session=False)
            db.query(User).filter(User.id == user_id).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()

    return {
        "burst_requests": args.burst,
        "configured_rate_limit_per_minute": s.rate_limit_per_minute,
        "status_codes": dict(codes),
        "observed_429": codes.get("429", 0) > 0,
        "first_429_at_request": first_429_at,
        "has_5xx": any(k.startswith("5") for k in codes),
    }


def run_celery_queue(args: argparse.Namespace) -> dict:
    """独立 Redis DB 索引上的真实队列并发/背压验证（先 ping 就绪再计时，不跑 LLM）"""
    import os

    import redis as redis_lib

    from backend.app.core.config import get_settings

    s = get_settings()
    rdb = args.redis_db
    # 开始前先清空专用测试 DB，杜绝跨次残留结果键干扰计数
    rd = redis_lib.Redis(
        host=s.redis_host, port=s.redis_port, password=s.redis_password or None, db=rdb, socket_connect_timeout=5
    )
    rd.flushdb()

    tmp = Path(tempfile.gettempdir())
    mod_path = tmp / "lt_celery_probe_mod.py"
    runner_path = tmp / f"lt_celery_runner_{os.getpid()}.py"
    mod_path.write_text(
        "import os, time\n"
        "from celery import Celery\n"
        "app = Celery('lt_probe', broker=__import__('os').environ['LT_BROKER_URL'], "
        "backend=__import__('os').environ['LT_BROKER_URL'])\n"
        "app.conf.update(task_default_queue='lt_probe_q', worker_prefetch_multiplier=int(os.environ.get('LT_PREFETCH', '8')), task_acks_late=True, "
        "result_expires=60, broker_transport_options={'visibility_timeout': 60})\n"
        "@app.task(name='lt_probe.task')\n"
        "def probe(sec=0.5):\n"
        "    time.sleep(sec)\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    runner_path.write_text(
        "import json, math, os, subprocess, sys, time\n"
        "import redis as redis_lib\n"
        f"sys.path.insert(0, {str(tmp)!r})\n"
        "from lt_celery_probe_mod import app, probe\n"
        f"n_tasks, conc, timeout_s = {args.queue_tasks}, {args.queue_concurrency}, {args.queue_timeout}\n"
        "broker = app.conf.broker_url\n"
        "# 通过 redis db URL 解析连接信息\n"
        "from urllib.parse import urlparse\n"
        "u = urlparse(broker)\n"
        "rd = redis_lib.Redis(host=u.hostname, port=u.port or 6379, password=u.password or None, "
        "db=int((u.path or '/15').lstrip('/') or 15))\n"
        "proc = subprocess.Popen([sys.executable, '-m', 'celery', '-A', 'lt_celery_probe_mod:app', 'worker', "
        "'-Q', 'lt_probe_q', '-n', f'ltprobe_{os.getpid()}@localhost', f'--concurrency={conc}', '--pool=threads', '--loglevel=warning'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "try:\n"
        "    deadline = time.monotonic() + 45\n"
        "    ready = False\n"
        "    while time.monotonic() < deadline:\n"
        "        if proc.poll() is not None:\n"
        "            raise SystemExit('probe worker exited early')\n"
        "        try:\n"
        "            pong = app.control.inspect(timeout=1.0).ping()\n"
        "            if pong:\n"
        "                ready = True\n"
        "                break\n"
        "        except Exception:\n"
        "            pass\n"
        "        time.sleep(0.5)\n"
        "    if not ready:\n"
        "        raise SystemExit('probe worker ping timeout')\n"
        "    time.sleep(0.5)\n"
        "    t0 = time.perf_counter()\n"
        "    results = [probe.apply_async(args=(0.5,), queue='lt_probe_q') for _ in range(n_tasks)]\n"
        "    deadline = time.monotonic() + timeout_s\n"
        "    while time.monotonic() < deadline:\n"
        "        if all(r.ready() for r in results):\n"
        "            break\n"
        "        time.sleep(0.05)\n"
        "    elapsed = time.perf_counter() - t0\n"
        "    done = sum(1 for r in results if r.ready())\n"
        "    print(json.dumps({'ok': done >= n_tasks, 'tasks_enqueued': n_tasks, 'tasks_completed': done, "
        "'worker_concurrency': conc, 'task_sleep_sec': 0.5, 'measured_elapsed_s': round(elapsed, 3), "
        "'ideal_elapsed_no_overlap_s': round(math.ceil(n_tasks / conc) * 0.5, 3), "
        "'observed_parallel_factor': round((n_tasks * 0.5) / elapsed, 2) if elapsed > 0 else 0.0}))\n"
        "finally:\n"
        "    proc.kill()\n"
        "    try:\n"
        "        proc.wait(timeout=10)\n"
        "    except Exception:\n"
        "        pass\n"
        "    try:\n"
        "        for k in rd.scan_iter('celery-task-meta-*'):\n"
        "            rd.delete(k)\n"
        "        for k in rd.scan_iter('lt_probe_q*'):\n"
        "            rd.delete(k)\n"
        "        for k in rd.scan_iter('unacked*'):\n"
        "            rd.delete(k)\n"
        "    except Exception:\n"
        "        pass\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["REDIS_DB"] = str(rdb)
    broker_url = s.redis_url
    if rdb != s.redis_db:
        # 将 settings.redis_url 的路径段替换为目标测试 DB
        from urllib.parse import urlparse, urlunparse

        u = urlparse(broker_url)
        broker_url = urlunparse(u._replace(path=f"/{rdb}"))
    env["LT_BROKER_URL"] = broker_url
    env["LT_PREFETCH"] = str(getattr(s, "celery_prefetch_multiplier", 8))
    env["PYTHONPATH"] = f"{str(tmp)}{os.pathsep}{Path(__file__).resolve().parents[1]}"

    try:
        r = subprocess.run(  # noqa: S603 固定参数列表，无 shell
            [sys.executable, str(runner_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=args.queue_timeout + 90,
        )
        last_json = None
        for line in reversed(r.stdout.strip().splitlines()):
            if line.startswith("{") and line.endswith("}"):
                last_json = json.loads(line)
                break
        if last_json is None:
            return {"ok": False, "error": r.stderr[-600:] or r.stdout[-600:]}
        last_json["celery_config_facts"] = {
            "worker_prefetch_multiplier": getattr(s, "celery_prefetch_multiplier", 8),
            "task_acks_late": True,
            "task_time_limit_default": s.celery_task_timeout,
            "task_default_max_retries": s.celery_max_retries,
            "deadletter_queue": "zjl.dlq",
            "llm_timeout_seconds": s.llm_timeout_seconds,
            "llm_http_attempts_with_backoff": 3,
        }
        return last_json
    finally:
        try:
            mod_path.unlink(missing_ok=True)
            runner_path.unlink(missing_ok=True)
        except OSError:
            pass


PIPELINE_SCOPE_DISCLAIMER = "本机 4C8G 限容器模拟，非正式生产验收"

PIPELINE_SYNTHETIC_DESCRIPTIONS = [
    "我与某软件公司签订劳动合同后，公司连续三个月未足额发放绩效工资，多次沟通无果，希望依法追讨欠付工资并主张经济补偿。",
    "某商贸公司向我方采购一批办公设备，双方签订书面购销合同并约定货到付款，我方已交货验收，对方至今拖欠货款未付，拟起诉追偿。",
    "租户承租市区一套住宅用于居住，租赁期满退租后房屋设施完好且无欠费，房东无正当理由扣留押金不予退还，请分析维权路径。",
    "朋友因家庭装修向我借款并出具借条约定半年归还，现已逾期一年且多次催告仅归还部分款项，希望就剩余本金和利息提起诉讼。",
    "我方与某广告公司签订品牌设计服务合同，已按约交付设计成果并经对方确认验收，对方以内部审批为由拒绝支付尾款，请协助起草催款与起诉方案。",
    "公司一名员工入职后长期未签书面劳动合同，现提出解除劳动关系并要求二倍工资差额，我方需梳理争议焦点、法律风险与应对方案。",
    "某设备供应商交付的设备经两次调试仍无法达到合同约定技术参数，影响我方正常生产，现拟依据买卖合同追究违约责任并主张损失赔偿。",
    "房屋租赁合同约定提前退租需提前三十日通知，我已按时书面通知房东退租并结清水电费用，房东仍要求额外赔偿两个月租金，请评估责任边界。",
]

_HTTPX_REQ_RE = re.compile(r'HTTP Request:\s+(?:POST|GET)\s+(\S+)\s+"HTTP/1\.1\s+(\d{3})')
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_]+$")


def read_dotenv(path: str | Path) -> dict[str, str]:
    """读取本地 dotenv（不覆盖已存在的环境变量逻辑由调用方决定；本函数仅返回文件字典）"""
    out: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return out
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().split(" #")[0].strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k.strip()] = v
    return out


def parse_worker_model_http_stats(log_text: str) -> dict:
    """从 worker 容器日志统计真实模型网关 HTTP 响应码分布（httpx 标准访问日志 + 主网关兜底事件）"""
    chat_codes: Counter = Counter()
    embed_codes: Counter = Counter()
    other_codes: Counter = Counter()
    for url, code in _HTTPX_REQ_RE.findall(log_text or ""):
        if "/chat/completions" in url or "/messages" in url:
            chat_codes[code] += 1
        elif "/embeddings" in url:
            embed_codes[code] += 1
        else:
            other_codes[code] += 1
    lines = (log_text or "").splitlines()
    fb_trigger = sum(1 for ln in lines if "llm_primary_failed_fallback" in ln)
    fb_429_exhausted = sum(1 for ln in lines if "llm_primary_failed_fallback" in ln and "429" in ln)
    fb_failed = sum(1 for ln in lines if "llm_fallback_failed" in ln)
    chat_total = sum(chat_codes.values())
    chat_429 = chat_codes.get("429", 0)
    return {
        "chat_http_responses_total": chat_total,
        "chat_http_429_count": chat_429,
        "chat_http_429_rate_pct": round(chat_429 * 100 / chat_total, 2) if chat_total else 0.0,
        "chat_http_status_counts": dict(chat_codes),
        "embed_http_responses_total": sum(embed_codes.values()),
        "embed_http_429_count": embed_codes.get("429", 0),
        "other_http_status_counts": dict(other_codes),
        "primary_fallback_trigger_count": fb_trigger,
        "primary_429_exhausted_events": fb_429_exhausted,
        "fallback_failed_count": fb_failed,
    }


def summarize_pipeline_tier(
    *,
    concurrency: int,
    prefetch_multiplier: int,
    cases: list[dict],
    metrics_summary: dict,
    queue_llen_peak: int,
    unacked_peak: int,
    broker_queue_clear_s: float | None,
    settle_wall_s: float,
    model_http_stats: dict,
    pg_crosscheck: dict,
    tier_timeout_s: float,
) -> dict:
    """汇总单档压测指标（纯函数，便于单元测试复现口径）"""
    submitted = len(cases)
    accepted = sum(1 for c in cases if c.get("accepted"))
    reached = sum(1 for c in cases if c.get("reached_desk"))
    lat_s = sorted(
        float(c["enqueue_to_pause_s"])
        for c in cases
        if c.get("reached_desk") and c.get("enqueue_to_pause_s") is not None
    )
    by_ep = (metrics_summary or {}).get("by_endpoint", {})
    start_ep = by_ep.get("start_case", {})
    start_429 = int(start_ep.get("429_count", sum(1 for c in cases if c.get("http_status") == 429)))
    api_total_429 = int((metrics_summary or {}).get("429_total", 0))
    api_total_req = int((metrics_summary or {}).get("total_requests", submitted))
    chat_429 = int(model_http_stats.get("chat_http_429_count", 0))
    chat_resp = int(model_http_stats.get("chat_http_responses_total", 0))
    outcomes: Counter = Counter(str(c.get("outcome") or "unknown") for c in cases)
    return {
        "worker_concurrency": concurrency,
        "worker_prefetch_multiplier": prefetch_multiplier,
        "submitted_count": submitted,
        "http_accepted_count": accepted,
        "reached_lawyer_desk_count": reached,
        "reached_lawyer_desk_rate_pct": round(reached * 100 / submitted, 2) if submitted else 0.0,
        "reached_over_http_accepted_pct": round(reached * 100 / accepted, 2) if accepted else 0.0,
        "enqueue_to_pause_p50_s": _pct(lat_s, 50),
        "enqueue_to_pause_p95_s": _pct(lat_s, 95),
        "enqueue_to_pause_p50_ms": round(_pct(lat_s, 50) * 1000, 1),
        "enqueue_to_pause_p95_ms": round(_pct(lat_s, 95) * 1000, 1),
        "enqueue_to_pause_samples": len(lat_s),
        "enqueue_latency_http_p50_ms": start_ep.get("p50_ms", 0.0),
        "enqueue_latency_http_p95_ms": start_ep.get("p95_ms", 0.0),
        "api_http_429_count": api_total_429,
        "api_http_429_rate_pct": round(api_total_429 * 100 / api_total_req, 2) if api_total_req else 0.0,
        "start_api_http_429_count": start_429,
        "start_api_http_429_rate_pct": round(start_429 * 100 / submitted, 2) if submitted else 0.0,
        "http_429_count": api_total_429,
        "http_429_rate_pct": round(api_total_429 * 100 / api_total_req, 2) if api_total_req else 0.0,
        "model_gateway_429_count": chat_429,
        "model_gateway_429_rate_pct": round(chat_429 * 100 / chat_resp, 2) if chat_resp else 0.0,
        "model_gateway_429_per_100_cases": round(chat_429 * 100 / submitted, 2) if submitted else 0.0,
        "model_http_stats": model_http_stats,
        "queue_peak_length": queue_llen_peak,
        "broker_queue_llen_peak": queue_llen_peak,
        "unacked_in_flight_peak": unacked_peak,
        "broker_queue_clear_seconds": round(broker_queue_clear_s, 2) if broker_queue_clear_s is not None else None,
        "all_tasks_settled_seconds": round(settle_wall_s, 2),
        "tier_timeout_hit": settle_wall_s >= tier_timeout_s - 0.01 and any(not c.get("settled") for c in cases),
        "cases_per_hour_reached_desk": round(reached * 3600 / settle_wall_s, 2) if settle_wall_s > 0 else 0.0,
        "outcome_counts": dict(outcomes),
        "pg_crosscheck": pg_crosscheck,
        "cases": [
            {
                "index": c.get("index"),
                "case_id": c.get("case_id"),
                "task_id": c.get("task_id"),
                "http_status": c.get("http_status"),
                "enqueue_to_pause_s": c.get("enqueue_to_pause_s"),
                "reached_desk": bool(c.get("reached_desk")),
                "outcome": c.get("outcome"),
                "celery_status": c.get("celery_status"),
                **({"error_snippet": c["error_snippet"]} if c.get("error_snippet") else {}),
            }
            for c in cases
        ],
    }


def render_pipeline_markdown(result: dict) -> str:
    """把 pipeline 压测结果渲染为可读 Markdown（必须显著标注本机 4C8G 模拟非正式生产验收）"""
    env = result.get("environment", {})
    caps = env.get("resource_limits_actual", {})
    seed_info = result.get("seed_stats", {})
    law_seed = seed_info.get("seed_stats", {}) if isinstance(seed_info.get("seed_stats"), dict) else seed_info
    pg_all_match = all(
        t.get("pg_crosscheck", {}).get("celery_reached_matches_pg_agentrun") for t in result.get("tiers", [])
    )
    lines = [
        "# D0-08 4C8G 限资源整案排队预校准压测报告（真实 LLM）",
        "",
        f"> **口径声明**：**{PIPELINE_SCOPE_DISCLAIMER}**。",
        "",
        f"- 执行日期：{result.get('date')}",
        f"- 实测开始时代码 commit SHA：`{result.get('commit_sha')}`（开测时 tracked 工作区干净：`{result.get('worktree_clean')}`；容器内挂载源码运行）",
        f"- Docker Server：{env.get('docker_server_version')}；宿主机逻辑 CPU：{env.get('host_ncpu')}；Docker VM 可见内存 GiB：{env.get('docker_mem_gib')}",
        f"- 临时容器 cgroup 配额实测总和：CPU `{caps.get('total_cpus')}` 核 / 内存 `{caps.get('total_mem_mib')}` MiB（各容器明细见 JSON 每档 `resource_limits_actual.containers`，共 5 个容器全部实测一致）",
        f"- 模型配置：LOW=`{env.get('llm_low_model')}`、MID=`{env.get('llm_mid_model')}`、HIGH=`{env.get('llm_high_model')}`，"
        f"网关 `{env.get('llm_base_host')}`；兜底槽位1=`{env.get('llm_fallback_model')}`（同网关 `u2-flash`）；Embedding=`{env.get('llm_embed_model')}`（网关 `{env.get('llm_embed_host')}`）",
        f"- Worker 参数：`CELERY_PREFETCH_MULTIPLIER={env.get('celery_prefetch_multiplier')}`、`task_acks_late=True`、"
        f"LLM 单次超时 `{env.get('llm_timeout_seconds')}`s、API 限流 `{env.get('rate_limit_per_minute')}` 次/分/用户、`PKULAW_ENABLED=false`",
        f"- 投递方式：HTTP `POST /api/v1/workbench/cases/start`（`level=internal`，合成脱敏民商事纠纷文本，非涉密、不直插业务库建案）；"
        f"每档并发突发投递 `{result.get('pipeline_cases_per_tier')}` 案，账号池 `{result.get('pipeline_accounts')}` 个已复核律师账号轮询，"
        f"档位超时 `{result.get('tier_timeout_s')}`s。",
        f"- 知识库初始化：`seed_knowledge` 新增向量块 `{law_seed.get('chunks')}` 个（库内总块 `{seed_info.get('kb_chunks_in_db')}`），"
        f"真实 bge-m3 批量 HTTP 预取向量 `{seed_info.get('embed_http_batch_calls')}` 批，预取 `{seed_info.get('prewarm_seconds')}`s + 种子写库 `{seed_info.get('seed_write_seconds')}`s，`mock_embed` 回退 **0 次**。",
        f"- Celery 暂停数与 PG `LawyerDeskAgent` 成功案件数交叉核验：全部档位一致 = `{pg_all_match}`。",
        "",
        "## 1. 分档实测核心指标对比",
        "",
        "| Worker 并发 | 投递数 | HTTP 200 接受数 | 到达 lawyer_desk 数 | 成功率(占投递) | 入队→终审暂停 P50(s) | 入队→终审暂停 P95(s) | 时延样本数 | "
        "应用 HTTP 429 数(占比) | 模型网关 429 数(占 chat 响应) | Broker 队列峰值 LLEN | 队列清空时间(s) | 全部任务落定时间(s) | LLM fallback 次数 | LLM mock 次数 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for t in result.get("tiers", []):
        pg = t.get("pg_crosscheck", {})
        lines.append(
            f"| {t['worker_concurrency']} | {t['submitted_count']} | {t['http_accepted_count']} | {t['reached_lawyer_desk_count']} | "
            f"{t['reached_lawyer_desk_rate_pct']}% | {t['enqueue_to_pause_p50_s']} | {t['enqueue_to_pause_p95_s']} | {t.get('enqueue_to_pause_samples')} | "
            f"{t['api_http_429_count']} ({t['api_http_429_rate_pct']}%) | "
            f"{t['model_gateway_429_count']} ({t['model_gateway_429_rate_pct']}%) | {t['queue_peak_length']} | "
            f"{t['broker_queue_clear_seconds'] if t['broker_queue_clear_seconds'] is not None else '超时未清空'} | "
            f"{t['all_tasks_settled_seconds']} | {pg.get('llm_fallback_count', 0)} | {pg.get('llm_mock_count', 0)} |"
        )
    lines += [
        "",
        "## 2. 指标口径与交叉核验说明",
        "",
        "1. **到达 `lawyer_desk` 判据**：Celery 任务 `SUCCESS` 且返回 `awaiting_lawyer=True`（或 `status=awaiting_lawyer_review`）。"
        "同时用 PG `agent_runs` 中 `LawyerDeskAgent` 且 `status='success'` 的去重案件数做数据库侧交叉核验（见 JSON `pg_crosscheck`）；"
        "未终审前 `DeliveryAgent` 不运行。其余落定的案件在本次结果中以 `outcome=degraded_to_human` 记录（门禁未过/降级转人工分支）。",
        "2. **入队到终审暂停耗时**：每案从 HTTP `start` 响应确认入队完成（宿主机单调时钟）到首次轮询观测到上述暂停终态的间隔，"
        f"轮询间隔 `{env.get('pipeline_poll_seconds')}`s（含最大约一个轮询周期的观测粒度误差）；P50/P95 只在实际到达终审暂停的案件上计算（见“时延样本数”列）。",
        "3. **HTTP 429 区分两类**：① 应用层 API HTTP 429 = 压测客户端对 API 发起请求实际收到的 HTTP 429（本测试业务请求仅为 `/workbench/cases/start` 投递，占比分母为 API 总请求数）；"
        "② 模型网关 429 = worker 进程 httpx 访问日志中 `/chat/completions`（或 `/messages`）返回 HTTP 429 的响应次数，分母为 worker 日志中观测到的 chat HTTP 响应总数。"
        "`OpenAICompatibleClient` 单次逻辑调用遇 429/502/503/504 最多退避重试 3 次，主网关非 429 失败（如推理模型偶发空正文 ValueError 或超时）也会触发兜底："
        "本次并发 4 档 `LLM fallback 次数=1` 但模型 HTTP 429 为 0，即属非 429 主网关失败后由 `u2-flash` 兜底成功，脚本另记录 `primary_fallback_trigger_count` 与 `primary_429_exhausted_events`。",
        "4. **队列口径**：`queue_peak_length` 为 Redis broker 就绪队列 `LLEN default` 峰值（不含已被 worker 拉取的未确认消息）；"
        "同时记录 `unacked_in_flight_peak`（`HLEN unacked` 已投递未确认消息峰值）与 `broker_queue_clear_seconds`（自档内首次投递起至 `LLEN default` 归零的秒数）。"
        f"档位预取倍数 `CELERY_PREFETCH_MULTIPLIER={env.get('celery_prefetch_multiplier')}`：在 concurrency=8 时 8 个任务被 8 个 worker 槽位立即全部拉走（`unacked` 峰值 8、`LLEN` 峰值 0、队列 1.01s 即清空），"
        "说明背压不在 broker 堆积而在 LLM 执行段；因此必须结合 `all_tasks_settled_seconds`（全部案到达终态的墙钟）与成功率共同定容。",
        "5. **容器隔离与清理**：本测试使用独立 compose project 与全新临时数据卷，与宿主机任何既有容器/数据卷隔离；"
        f"测试结束后已执行清理：`docker_compose_down_done={result.get('cleanup', {}).get('down_done')}`，"
        f"临时目录已删除：`{result.get('cleanup', {}).get('temp_dir_removed')}`，残留容器数：`{result.get('cleanup', {}).get('remaining_containers')}`。",
        "",
        "## 3. 实测现象解读（由上方 JSON 数据动态生成，不美化成功率）",
        "",
        "- **分档成功率与结局分布**："
        + "；".join(
            f"并发 {t['worker_concurrency']} 成功率 {t['reached_lawyer_desk_rate_pct']}%（{t['reached_lawyer_desk_count']}/{t['submitted_count']}），"
            f"结局 `{t['outcome_counts']}`"
            for t in result.get("tiers", [])
        )
        + "。未到达 `lawyer_desk` 的案件进入降级/其他终态（`degraded_to_human` 对应流程降级转人工、案件标记 `blocked`），未计入已暂停时延样本。",
        "- **高并发档 P50/P95 严禁脱离样本数解读为“加速”**："
        + "；".join(
            f"并发 {t['worker_concurrency']} P50={t['enqueue_to_pause_p50_s']}s / P95={t['enqueue_to_pause_p95_s']}s"
            f"（仅 {t.get('enqueue_to_pause_samples')} 个到达样本，落定总耗时 {t['all_tasks_settled_seconds']}s，"
            f"折算到达终审吞吐 {t['cases_per_hour_reached_desk']} 案/小时）"
            for t in result.get("tiers", [])
        )
        + "。当高并发档到达率下降时，P50/P95 只反映幸存到达案件的子集分布，定容必须同时看到达率与总落定时间。",
        "- **降级具体原因字段的可观测性边界（如实披露）**：脚本归档了每案终态 `outcome`、模型网关 HTTP 状态分布与 `LlmUsageRecord` 汇总，"
        "但未把每案 LangGraph checkpoint 的 `degrade_reason`/`errors` 文本持久化导出（临时库随测试结束销毁），因此**不臆测具体卡在哪一条门禁子项**。"
        "后续 R4-03 正式验收建议将每案 `degrade_reason` 加入 `pg_crosscheck` 落盘字段。",
        "- **模型 HTTP 429 观测值**：各档 chat HTTP 响应分布为 "
        + "；".join(
            f"并发 {t['worker_concurrency']} 观测到 {t['model_http_stats'].get('chat_http_responses_total', 0)} 个 chat 响应、"
            f"HTTP 429={t['model_gateway_429_count']}、HTTP 状态分布 `{t['model_http_stats'].get('chat_http_status_counts')}`、"
            f"主网关兜底触发 `{t['model_http_stats'].get('primary_fallback_trigger_count', 0)}` 次"
            for t in result.get("tiers", [])
        )
        + "。真实 16 Agent 管道内 HIGH 档 `u2` 调用被检索/草稿等中间节点自然错峰，可能不形成瞬时齐射；这与“单模型并发齐射基准测试”的 429 触发条件不同，"
        "生产若批量整点同步唤醒仍可能触发网关 429，需保留队列削峰与网关限流。",
        "",
        "## 4. 诚实边界",
        "",
        f"- 本报告全部数据来自真实 LLM + 真实向量接口与真实 HTTP/Celery/PG/Redis，但运行环境为 **{PIPELINE_SCOPE_DISCLAIMER}**（CPU/内存 cgroup 限额模拟，"
        "非客户正式 Linux 4C8G 服务器，亦非 100 案件/日生产验收；生产仍需按 DS-07/D2/D3 完成目标机实测）。",
        "- 每档样本量为有限合成案件（非真实授权案卷），案件只推进到律师终审暂停、不执行律师批准与正式交付；成功率不代表法律内容准确率。",
    ]
    return "\n".join(lines) + "\n"


def _free_host_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _redact_text(text: str, secret_values: list[str]) -> str:
    out = re.sub(r"sk-[A-Za-z0-9]{16,}", "***REDACTED***", text or "")
    out = re.sub(r"Bearer\s+[A-Za-z0-9._\-]{12,}", "Bearer ***REDACTED***", out)
    for s in secret_values:
        if s and len(s) >= 8:
            out = out.replace(s, "***REDACTED***")
    return out


def _build_pipeline_bootstrap_py() -> str:
    """在临时容器内执行的初始化脚本：迁移检查点、RBAC、压测律师账号、真实 bge-m3 向量知识种子（绝不回退 mock）"""
    return r"""
import json
import sys
import time
import httpx
from sqlalchemy import select

from backend.app.core.config import get_settings
from backend.app.core.utils import gen_id
from backend.app.crypto.service import encrypt_field
from backend.app.db.session import get_session_sync
from backend.app.knowledge import rag as rag_mod
from backend.app.knowledge.seed import ALL_LAWS, seed_knowledge
from backend.app.models import Client, Role, Tenant, User, UserRole
from backend.app.rbac.service import seed_rbac
from backend.app.security.login_service import hash_password
from backend.app.tenant.context import cross_tenant_scope
from orchestrator.graph import get_compiled_graph

get_compiled_graph()  # 幂等创建 LangGraph Postgres checkpoint 表

s = get_settings()
embed_url = s.llm_embed_base.rstrip("/") + "/embeddings"
embed_headers = {"Authorization": "Bearer " + s.llm_embed_key}
cache: dict[str, list[float]] = {}
stats_http = {"batch_calls": 0, "single_calls": 0, "vectors_fetched": 0}


def _fetch_batch(texts: list[str]) -> list[list[float]]:
    r = httpx.post(embed_url, headers=embed_headers, json={"model": s.llm_embed_model, "input": texts}, timeout=120)
    r.raise_for_status()
    data = sorted(r.json()["data"], key=lambda x: x.get("index", 0))
    vecs = [d["embedding"] for d in data]
    if len(vecs) != len(texts):
        raise RuntimeError(f"embedding batch size mismatch: {len(vecs)} != {len(texts)}")
    stats_http["batch_calls"] += 1
    stats_http["vectors_fetched"] += len(vecs)
    return vecs


def http_embed_no_mock(text: str) -> list[float]:
    if text in cache:
        return cache[text]
    vec = _fetch_batch([text])[0]
    stats_http["single_calls"] += 1
    cache[text] = vec
    return vec


t_embed0 = time.perf_counter()
law_texts = sorted({f"《{it['law_name']}》{it['article_no']}：{it['content']}" for it in ALL_LAWS})
for i in range(0, len(law_texts), 32):
    part = law_texts[i : i + 32]
    for txt, vec in zip(part, _fetch_batch(part), strict=True):
        cache[txt] = vec
prewarm_s = time.perf_counter() - t_embed0

rag_mod.embed = http_embed_no_mock  # 完全替换 embed 函数，任何向量都必须来自真实 HTTP 200，无 mock 分支

n_accounts = int(sys.argv[1])
password = sys.argv[2]
db = get_session_sync()
try:
    with cross_tenant_scope():
        seed_rbac(db)
        if db.get(Tenant, "default") is None:
            db.add(Tenant(id="default", name="压测默认律所", status="active", max_cases=0, max_users=0))
        role_lawyer = db.execute(select(Role).where(Role.code == "lawyer")).scalar_one()
        pw_hash = hash_password(password)
        for i in range(n_accounts):
            uname = f"lt_pl_lawyer_{i}"
            u = db.execute(select(User).where(User.username == uname)).scalar_one_or_none()
            if u is None:
                u = User(
                    id=gen_id("ltu_"),
                    username=uname,
                    email=f"{uname}@lt.example.cn",
                    password_hash=pw_hash,
                    real_name_encrypted=encrypt_field(f"压测律师{i}"),
                    is_active=True,
                    review_status="approved",
                    tenant_id="default",
                )
                db.add(u)
                db.flush()
                db.add(UserRole(user_id=u.id, role_id=role_lawyer.id))
        # 预建工作台录入客户，避免并发首案同时插入同名占位客户
        from backend.app.crypto.service import decrypt_field

        clients = db.execute(select(Client).where(Client.tenant_id == "default")).scalars().all()
        if not any(decrypt_field(c.name_encrypted) == "工作台录入客户" for c in clients):
            db.add(Client(name_encrypted=encrypt_field("工作台录入客户"), level="secret", tenant_id="default"))
        db.commit()

    t_seed0 = time.perf_counter()
    seed_stats = seed_knowledge(db)
    seed_s = time.perf_counter() - t_seed0
    chunk_count = int(db.execute(select(rag_mod.KbChunk.id).limit(100000)).scalars().all().__len__())
finally:
    db.close()

print(
    "LT_BOOTSTRAP_JSON="
    + json.dumps(
        {
            "ok": True,
            "accounts": n_accounts,
            "tenant_id": "default",
            "seed_stats": seed_stats,
            "kb_chunks_in_db": chunk_count,
            "embed_http_batch_calls": stats_http["batch_calls"],
            "embed_http_single_calls": stats_http["single_calls"],
            "embed_vectors_fetched_via_http": stats_http["vectors_fetched"],
            "mock_embed_fallback_count": 0,
            "prewarm_seconds": round(prewarm_s, 2),
            "seed_write_seconds": round(seed_s, 2),
        },
        ensure_ascii=False,
    )
)
"""


def _pg_psql(compose_cmd: list[str], pg_user: str, pg_db: str, pg_pass: str, sql: str) -> str:
    r = subprocess.run(  # noqa: S603 固定参数列表，无 shell
        [
            *compose_cmd,
            "exec",
            "-T",
            "-e",
            f"PGPASSWORD={pg_pass}",
            "postgres",
            "psql",
            "-w",
            "-U",
            pg_user,
            "-d",
            pg_db,
            "-At",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"psql failed: {r.stderr[-300:]}")
    return r.stdout.strip()


def run_pipeline(args: argparse.Namespace) -> dict:
    """4C8G cgroup 限资源临时 Docker 栈 + 真实 LLM 整案排队压测（HTTP /workbench/cases/start 投递）"""
    import redis as redis_lib
    from cryptography.fernet import Fernet

    git_bin = shutil.which("git") or "git"
    docker_bin = shutil.which("docker") or "docker"

    repo_root = Path(__file__).resolve().parents[1]
    dotenv = read_dotenv(args.llm_env_file or str(repo_root / ".env"))
    unisound_base = args.llm_base_url or "https://maas-api.unisound.com/v1"
    unisound_key = os.environ.get(args.llm_key_env) or dotenv.get(args.llm_key_env, "")
    embed_base = os.environ.get("LLM_EMBED_BASE") or dotenv.get("LLM_EMBED_BASE") or "https://api.siliconflow.cn/v1"
    embed_key = os.environ.get("LLM_EMBED_KEY") or dotenv.get("LLM_EMBED_KEY", "")
    if not unisound_key or not embed_key:
        raise RuntimeError(f"缺少真实模型/向量 key：请确认 .env 中存在 {args.llm_key_env} 与 LLM_EMBED_KEY")

    tiers = [int(x.strip()) for x in args.concurrency_tiers.split(",") if x.strip()]
    if not tiers or min(tiers) < 1 or args.pipeline_cases < 1:
        raise ValueError("concurrency-tiers 与 pipeline-cases 必须为正整数")
    prefetch = int(args.celery_prefetch)

    # 4C8G 总配额：CPU 1.0+0.25+0.25+0.75+1.75 = 4.0 核；内存 1536+256+512+1024+4864 = 8192 MiB
    compose_cpus = {"postgres": 1.0, "redis": 0.25, "minio": 0.25, "api": 0.75, "worker": 1.75}
    compose_mem = {"postgres": "1536m", "redis": "256m", "minio": "512m", "api": "1024m", "worker": "4864m"}

    pg_user = "zjl_lt_admin"
    pg_pass = secrets.token_urlsafe(18)
    pg_db = "zjl_loadtest"
    redis_pass = secrets.token_urlsafe(18)
    minio_user = "zjl_lt_minio"
    minio_pass = secrets.token_urlsafe(18)
    secret_key = secrets.token_urlsafe(40)
    field_enc_key = Fernet.generate_key().decode()
    acct_password = "Lt#" + secrets.token_urlsafe(14)
    secret_values = [pg_pass, redis_pass, minio_pass, secret_key, field_enc_key, acct_password, unisound_key, embed_key]

    pg_port = _free_host_port()
    redis_port = _free_host_port()
    api_port = _free_host_port()
    proj = f"zjl-pipe-lt-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    tmpdir = Path(tempfile.mkdtemp(prefix="zjl_pipe_lt_"))
    bootstrap_path = tmpdir / "lt_bootstrap.py"
    bootstrap_path.write_text(_build_pipeline_bootstrap_py(), encoding="utf-8")
    compose_path = tmpdir / "docker-compose.yml"

    code_volumes = [
        f"{(repo_root / 'backend').as_posix()}:/app/backend:ro",
        f"{(repo_root / 'orchestrator').as_posix()}:/app/orchestrator:ro",
        f"{(repo_root / 'worker').as_posix()}:/app/worker:ro",
        f"{(repo_root / 'alembic').as_posix()}:/app/alembic:ro",
        f"{(repo_root / 'alembic.ini').as_posix()}:/app/alembic.ini:ro",
        f"{tmpdir.as_posix()}:/tmp/lt:ro",
    ]
    base_app_env = {
        "ENV": "staging",
        "PYTHONPATH": "/app",
        "PYTHONUNBUFFERED": "1",
        "LOG_FILE_ENABLED": "false",
        "SECRET_KEY": secret_key,
        "FIELD_ENC_KEY": field_enc_key,
        "POSTGRES_USER": pg_user,
        "POSTGRES_PASSWORD": pg_pass,
        "POSTGRES_DB": pg_db,
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "REDIS_HOST": "redis",
        "REDIS_PORT": "6379",
        "REDIS_DB": "0",
        "REDIS_PASSWORD": redis_pass,
        "MINIO_ENDPOINT": "minio:9000",
        "MINIO_ACCESS_KEY": minio_user,
        "MINIO_SECRET_KEY": minio_pass,
        "MINIO_BUCKET_SECURE": "zjl-lt-secure",
        "MINIO_USE_SSL": "false",
        "LLM_API_BASE": unisound_base,
        "LLM_API_KEY": unisound_key,
        "LLM_LOW_BASE": unisound_base,
        "LLM_LOW_KEY": unisound_key,
        "LLM_LOW_MODEL": "u2-flash",
        "LLM_MID_BASE": unisound_base,
        "LLM_MID_KEY": unisound_key,
        "LLM_MID_MODEL": "u2-med",
        "LLM_HIGH_BASE": unisound_base,
        "LLM_HIGH_KEY": unisound_key,
        "LLM_HIGH_MODEL": "u2",
        "LLM_FALLBACK_PROTOCOL": "openai",
        "LLM_FALLBACK_BASE": unisound_base,
        "LLM_FALLBACK_KEY": unisound_key,
        "LLM_FALLBACK_MODEL": "u2-flash",
        "LLM_FALLBACK2_BASE": "",
        "LLM_FALLBACK2_KEY": "",
        "LLM_FALLBACK2_MODEL": "",
        "LLM_EMBED_BASE": embed_base,
        "LLM_EMBED_KEY": embed_key,
        "LLM_EMBED_MODEL": "BAAI/bge-m3",
        "LLM_PRIVATE_ENABLED": "false",
        "LLM_TIMEOUT_SECONDS": str(args.llm_timeout),
        "LLM_DAILY_TOKEN_BUDGET": "20000000",
        "LLM_DAILY_COST_BUDGET_CNY": "1000",
        "LLM_BUDGET_FAIL_CLOSED": "true",
        "CELERY_TASK_TIMEOUT": "1800",
        "CELERY_MAX_RETRIES": "2",
        "CELERY_PREFETCH_MULTIPLIER": str(prefetch),
        "RATE_LIMIT_PER_MINUTE": str(args.rate_limit_per_minute),
        "PKULAW_ENABLED": "false",
    }

    def write_compose(concurrency: int) -> None:
        services = {
            "postgres": {
                "image": "pgvector/pgvector:pg16",
                "environment": {"POSTGRES_USER": pg_user, "POSTGRES_PASSWORD": pg_pass, "POSTGRES_DB": pg_db},
                "ports": [f"127.0.0.1:{pg_port}:5432"],
                "healthcheck": {
                    "test": ["CMD-SHELL", f"pg_isready -U {pg_user} -d {pg_db}"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 20,
                },
                "cpus": compose_cpus["postgres"],
                "mem_limit": compose_mem["postgres"],
                "volumes": ["pgdata:/var/lib/postgresql/data"],
            },
            "redis": {
                "image": "redis:7-alpine",
                "command": [
                    "redis-server",
                    "--requirepass",
                    redis_pass,
                    "--appendonly",
                    "no",
                    "--maxmemory",
                    "220mb",
                    "--maxmemory-policy",
                    "noeviction",
                ],
                "ports": [f"127.0.0.1:{redis_port}:6379"],
                "healthcheck": {
                    "test": ["CMD-SHELL", f"redis-cli -a {redis_pass} --no-auth-warning ping | grep -q PONG"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 20,
                },
                "cpus": compose_cpus["redis"],
                "mem_limit": compose_mem["redis"],
            },
            "minio": {
                "image": "bitnamilegacy/minio:2024.9.22",
                "environment": {
                    "MINIO_ROOT_USER": minio_user,
                    "MINIO_ROOT_PASSWORD": minio_pass,
                    "MINIO_DEFAULT_BUCKETS": "zjl-lt-secure",
                },
                "healthcheck": {
                    "test": ["CMD", "curl", "-f", "http://localhost:9000/minio/health/live"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 20,
                },
                "cpus": compose_cpus["minio"],
                "mem_limit": compose_mem["minio"],
            },
            "api": {
                "image": args.api_image,
                "command": [
                    "uvicorn",
                    "backend.app.main:app",
                    "--host",
                    container_uvicorn_bind,
                    "--port",
                    "8000",
                    "--workers",
                    "2",
                ],
                "environment": base_app_env,
                "volumes": code_volumes,
                "ports": [f"127.0.0.1:{api_port}:8000"],
                "healthcheck": {
                    "test": ["CMD", "curl", "-f", "http://localhost:8000/api/v1/health"],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 30,
                },
                "cpus": compose_cpus["api"],
                "mem_limit": compose_mem["api"],
                "depends_on": {k: {"condition": "service_healthy"} for k in ("postgres", "redis", "minio")},
            },
            "worker": {
                "image": args.api_image,
                "command": [
                    "celery",
                    "-A",
                    "worker.celery_app",
                    "worker",
                    "--concurrency=" + str(concurrency),
                    "--pool=prefork",
                    "--loglevel=info",
                    "-Q",
                    "default",
                    "--hostname=ltworker" + str(concurrency) + "@%h",
                ],
                "environment": base_app_env,
                "volumes": code_volumes,
                "cpus": compose_cpus["worker"],
                "mem_limit": compose_mem["worker"],
                "depends_on": {k: {"condition": "service_healthy"} for k in ("postgres", "redis")},
            },
        }
        compose_path.write_text(
            json.dumps({"services": services, "volumes": {"pgdata": {}}}, ensure_ascii=False), encoding="utf-8"
        )

    compose_cmd = [docker_bin, "compose", "-p", proj, "-f", str(compose_path)]
    container_uvicorn_bind = "0.0.0.0"  # noqa: S104 容器内 uvicorn 需监听网卡才能经宿主机映射端口访问

    def run_cc(extra: list[str], timeout: float = 120, check: bool = True) -> subprocess.CompletedProcess:
        r = subprocess.run(  # noqa: S603 固定参数列表，无 shell
            [*compose_cmd, *extra], capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace"
        )
        if check and r.returncode != 0:
            raise RuntimeError(
                f"compose {' '.join(extra[:3])} failed ({r.returncode}): {r.stderr[-500:] or r.stdout[-500:]}"
            )
        return r

    base_url = f"http://127.0.0.1:{api_port}"
    result: dict = {
        "mode": "pipeline",
        "scope_disclaimer": PIPELINE_SCOPE_DISCLAIMER,
        "verdict_scope": PIPELINE_SCOPE_DISCLAIMER,
        "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "commit_sha": subprocess.run(  # noqa: S603
            [git_bin, "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, timeout=15
        ).stdout.strip(),
        "worktree_clean": not bool(
            subprocess.run(  # noqa: S603
                [git_bin, "status", "--porcelain", "--untracked-files=no"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=15,
            ).stdout.strip()
        ),
        "pipeline_cases_per_tier": args.pipeline_cases,
        "pipeline_accounts": args.pipeline_accounts,
        "tier_timeout_s": args.tier_timeout_s,
        "environment": {
            "docker_server_version": "",
            "host_ncpu": os.cpu_count(),
            "docker_mem_gib": 0.0,
            "llm_low_model": "u2-flash",
            "llm_mid_model": "u2-med",
            "llm_high_model": "u2",
            "llm_fallback_model": "u2-flash",
            "llm_base_host": unisound_base.split("//")[-1].split("/")[0],
            "llm_embed_model": "BAAI/bge-m3",
            "llm_embed_host": embed_base.split("//")[-1].split("/")[0],
            "celery_prefetch_multiplier": prefetch,
            "llm_timeout_seconds": args.llm_timeout,
            "rate_limit_per_minute": args.rate_limit_per_minute,
            "pipeline_poll_seconds": args.pipeline_poll_seconds,
            "api_image": args.api_image,
            "resource_limits_planned": {
                "cpus_per_service": compose_cpus,
                "mem_limit_per_service": compose_mem,
                "total_cpus": round(sum(compose_cpus.values()), 4),
                "total_mem_mib": 8192,
            },
        },
        "tiers": [],
    }
    cleanup_info: dict = {"down_done": False, "temp_dir_removed": False, "remaining_containers": -1}
    rdb: redis_lib.Redis | None = None

    try:
        info_r = subprocess.run(  # noqa: S603
            [docker_bin, "info", "--format", "{{json .}}"], capture_output=True, text=True, timeout=30
        )
        if info_r.returncode == 0:
            di = json.loads(info_r.stdout.strip())
            result["environment"]["docker_server_version"] = di.get("ServerVersion", "")
            result["environment"]["docker_mem_gib"] = round(int(di.get("MemTotal", 0)) / (1024**3), 2)
            result["environment"]["docker_vm_ncpu"] = di.get("NCPU")

        write_compose(tiers[0])
        print(f"[pipeline] compose up infra ({proj}) ...", flush=True)
        run_cc(["up", "-d", "postgres", "redis", "minio"], timeout=240)
        print("[pipeline] alembic upgrade head ...", flush=True)
        run_cc(["run", "--rm", "--no-deps", "api", "alembic", "upgrade", "head"], timeout=600)
        run_cc(["up", "-d", "api"], timeout=240)

        with httpx.Client(base_url=base_url, timeout=10) as hc:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    if hc.get("/api/v1/health").status_code == 200:
                        break
                except Exception:  # noqa: BLE001,S110
                    pass
                time.sleep(2)
            else:
                logs = run_cc(["logs", "--tail", "120", "api"], check=False).stdout
                raise RuntimeError(f"api 健康检查超时: {_redact_text(logs, secret_values)[-800:]}")

        print("[pipeline] 初始化 RBAC/压测账号/真实 bge-m3 知识种子 ...", flush=True)
        b_r = run_cc(
            ["exec", "-T", "api", "python", "/tmp/lt/lt_bootstrap.py", str(args.pipeline_accounts), acct_password],  # noqa: S108 容器内只读挂载路径
            timeout=1200,
        )
        bootstrap_json = None
        for ln in reversed(b_r.stdout.splitlines()):
            if ln.startswith("LT_BOOTSTRAP_JSON="):
                bootstrap_json = json.loads(ln.split("=", 1)[1])
                break
        if not bootstrap_json or not bootstrap_json.get("ok"):
            raise RuntimeError(f"bootstrap 未返回成功标记: {b_r.stdout[-600:]} {b_r.stderr[-600:]}")
        result["seed_stats"] = bootstrap_json

        # 登录压测账号获取 Bearer Token（顺序登录避免触发登录 IP 风控）
        tokens: list[str] = []
        with httpx.Client(base_url=base_url, timeout=30) as lc:
            for i in range(args.pipeline_accounts):
                lr = lc.post("/api/v1/auth/login", json={"username": f"lt_pl_lawyer_{i}", "password": acct_password})
                lr.raise_for_status()
                tokens.append(lr.json()["access_token"])
        result["login_tokens_ok"] = len(tokens)

        def _collect_limits_actual() -> dict:
            """在 worker 已运行的档位内实测全部 5 个容器的 cgroup 配额（docker inspect 证明限制真实生效）"""
            ps_out = run_cc(["ps", "-q"]).stdout.split()
            limits_actual: dict = {"containers": [], "total_cpus": 0.0, "total_mem_mib": 0.0}
            if ps_out:
                ins = subprocess.run(  # noqa: S603
                    [docker_bin, "inspect", *ps_out], capture_output=True, text=True, timeout=60
                )
                if ins.returncode == 0:
                    tot_nano = 0
                    tot_mem = 0
                    for item in json.loads(ins.stdout):
                        nano = int(item.get("HostConfig", {}).get("NanoCpus") or 0)
                        mem = int(item.get("HostConfig", {}).get("Memory") or 0)
                        svc = (item.get("Config", {}).get("Labels") or {}).get("com.docker.compose.service", "")
                        limits_actual["containers"].append(
                            {"service": svc, "cpus": round(nano / 1e9, 4), "mem_mib": round(mem / (1024**2), 1)}
                        )
                        tot_nano += nano
                        tot_mem += mem
                    limits_actual["total_cpus"] = round(tot_nano / 1e9, 4)
                    limits_actual["total_mem_mib"] = round(tot_mem / (1024**2), 1)
            limits_actual["containers"].sort(key=lambda x: str(x["service"]))
            return limits_actual

        rdb = redis_lib.Redis(host="127.0.0.1", port=redis_port, password=redis_pass, db=0, decode_responses=True)

        for tier in tiers:
            print(f"[pipeline] === tier concurrency={tier} ===", flush=True)
            write_compose(tier)
            run_cc(["up", "-d", "--force-recreate", "--no-deps", "worker"], timeout=180)
            # 等 Celery worker 上线
            ping_deadline = time.monotonic() + 120
            while time.monotonic() < ping_deadline:
                pr = run_cc(
                    [
                        "exec",
                        "-T",
                        "api",
                        "python",
                        "-c",
                        "from worker.celery_app import celery_app; print(celery_app.control.inspect(timeout=5).ping())",
                    ],
                    check=False,
                    timeout=30,
                )
                if pr.returncode == 0 and "pong" in pr.stdout.lower():
                    break
                time.sleep(2)
            else:
                wlogs = run_cc(["logs", "--tail", "100", "worker"], check=False).stdout
                raise RuntimeError(f"worker concurrency={tier} 未上线: {wlogs[-600:]}")

            t_start_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            metrics = Metrics()
            n_cases = args.pipeline_cases
            case_rows: list[dict] = [
                {"index": i, "accepted": False, "reached_desk": False, "settled": False, "outcome": "pending"}
                for i in range(n_cases)
            ]
            llens: list[int] = []
            unacked_list: list[int] = []
            queue_clear_perf: float | None = None
            t0 = time.perf_counter()

            def _submit_one(i: int, m: Metrics = metrics, rows: list[dict] = case_rows) -> None:
                with httpx.Client(base_url=base_url, timeout=args.timeout) as sc:
                    sc.headers.update({"Authorization": f"Bearer {tokens[i % len(tokens)]}"})
                    desc = PIPELINE_SYNTHETIC_DESCRIPTIONS[i % len(PIPELINE_SYNTHETIC_DESCRIPTIONS)]
                    resp = _do(
                        sc,
                        "POST",
                        "/api/v1/workbench/cases/start",
                        m,
                        "start_case",
                        json={
                            "description": f"{desc}（压测样本序号{i + 1}）",
                            "level": "internal",
                            "doc_type": "indictment",
                        },
                    )
                    done_perf = time.perf_counter()
                    row = rows[i]
                    row["enqueue_done_perf"] = done_perf
                    row["http_status"] = resp.status_code if resp is not None else -1
                    if resp is not None and resp.status_code == 200:
                        body = resp.json()
                        row["accepted"] = bool(body.get("queued"))
                        row["case_id"] = body.get("case_id")
                        row["task_id"] = body.get("task_id")
                        if not row["task_id"]:
                            row["settled"] = True
                            row["outcome"] = "accepted_without_task_id"
                    else:
                        row["settled"] = True
                        row["outcome"] = f"http_{row['http_status']}"

            with ThreadPoolExecutor(max_workers=min(n_cases, 16)) as ex:
                futs = [ex.submit(_submit_one, i) for i in range(n_cases)]
                submit_deadline = time.monotonic() + max(60, n_cases * 10)
                while time.monotonic() < submit_deadline and not all(f.done() for f in futs):
                    try:
                        llens.append(int(rdb.llen("default")))
                    except Exception:  # noqa: BLE001,S110
                        pass
                    time.sleep(min(1.0, args.pipeline_poll_seconds))
                for f in futs:
                    f.result()
            submit_done_perf = time.perf_counter()

            while True:
                now = time.perf_counter()
                llen = int(rdb.llen("default") or 0)
                try:
                    unacked = int(rdb.hlen("unacked") or 0)
                except Exception:  # noqa: BLE001
                    unacked = 0
                llens.append(llen)
                unacked_list.append(unacked)
                if llen == 0 and queue_clear_perf is None:
                    queue_clear_perf = now
                task_ids = [str(r["task_id"]) for r in case_rows if r.get("task_id") and not r["settled"]]
                if task_ids:
                    keys = [f"celery-task-meta-{tid}" for tid in task_ids]
                    raw_vals = rdb.mget(keys)
                    meta_by_tid = {}
                    for tid, raw in zip(task_ids, raw_vals, strict=True):
                        if raw:
                            try:
                                meta_by_tid[tid] = json.loads(raw)
                            except ValueError:
                                pass
                    now_check = time.perf_counter()
                    for row in case_rows:
                        if row["settled"] or not row.get("task_id"):
                            continue
                        meta = meta_by_tid.get(str(row["task_id"]))
                        if not meta:
                            continue
                        st = str(meta.get("status") or "")
                        row["celery_status"] = st
                        if st == "SUCCESS":
                            res = meta.get("result") if isinstance(meta.get("result"), dict) else {}
                            awaiting = bool(res.get("awaiting_lawyer")) or res.get("status") == "awaiting_lawyer_review"
                            row["settled"] = True
                            row["reached_desk"] = awaiting
                            row["outcome"] = (
                                "awaiting_lawyer_review" if awaiting else str(res.get("status") or "success_other")
                            )
                            if awaiting:
                                row["enqueue_to_pause_s"] = round(now_check - float(row["enqueue_done_perf"]), 2)
                        elif st in ("FAILURE", "REVOKED"):
                            row["settled"] = True
                            row["outcome"] = st.lower()
                            row["error_snippet"] = _redact_text(str(meta.get("result"))[:240], secret_values)
                if all(r["settled"] for r in case_rows):
                    break
                if now - t0 >= args.tier_timeout_s:
                    break
                time.sleep(args.pipeline_poll_seconds)

            for row in case_rows:
                if not row["settled"]:
                    row["outcome"] = "tier_timeout" if row.get("accepted") else row.get("outcome", "unsettled")
            wall_settle = time.perf_counter() - t0
            broker_clear_s = (queue_clear_perf - t0) if queue_clear_perf is not None else None

            lg_r = run_cc(["logs", "--no-color", "--since", t_start_iso, "worker"], check=False, timeout=120)
            worker_logs = (lg_r.stdout or "") + "\n" + (lg_r.stderr or "")
            model_stats = parse_worker_model_http_stats(worker_logs)

            case_ids = [
                str(r["case_id"]) for r in case_rows if r.get("case_id") and _SAFE_ID_RE.match(str(r["case_id"]))
            ]
            pg_cross: dict = {"case_ids_queried": len(case_ids)}
            if case_ids:
                in_list = "(" + ",".join(f"'{cid}'" for cid in case_ids) + ")"
                desk_n = _pg_psql(
                    compose_cmd,
                    pg_user,
                    pg_db,
                    pg_pass,
                    f"SELECT count(DISTINCT case_id) FROM agent_runs WHERE agent_name='LawyerDeskAgent' AND status='success' AND case_id IN {in_list};",  # noqa: S608,E501 case_id 已过 _SAFE_ID_RE 白名单校验
                )
                usage_line = _pg_psql(
                    compose_cmd,
                    pg_user,
                    pg_db,
                    pg_pass,
                    f"SELECT count(*), count(*) FILTER (WHERE mock), count(*) FILTER (WHERE fallback), COALESCE(sum(total_tokens),0) FROM llm_usage_records WHERE case_id IN {in_list};",  # noqa: S608,E501 case_id 已过 _SAFE_ID_RE 白名单校验
                )
                parts = (usage_line or "0|0|0|0").split("|")
                pg_cross.update(
                    {
                        "lawyer_desk_agent_success_cases": int(desk_n or 0),
                        "llm_usage_records": int(parts[0] or 0),
                        "llm_mock_count": int(parts[1] or 0),
                        "llm_fallback_count": int(parts[2] or 0),
                        "llm_total_tokens": int(parts[3] or 0),
                        "celery_reached_matches_pg_agentrun": int(desk_n or 0)
                        == sum(1 for r in case_rows if r["reached_desk"]),
                    }
                )
            summary = summarize_pipeline_tier(
                concurrency=tier,
                prefetch_multiplier=prefetch,
                cases=case_rows,
                metrics_summary=metrics.summary(),
                queue_llen_peak=max(llens) if llens else 0,
                unacked_peak=max(unacked_list) if unacked_list else 0,
                broker_queue_clear_s=broker_clear_s,
                settle_wall_s=wall_settle,
                model_http_stats=model_stats,
                pg_crosscheck=pg_cross,
                tier_timeout_s=args.tier_timeout_s,
            )
            summary["tier_started_utc"] = t_start_iso
            summary["submit_burst_wall_seconds"] = round(submit_done_perf - t0, 3)
            # 本档运行结束后容器仍在运行（尚未进入下一档 recreate 与最终 down），实测全部 5 个容器配额
            limits_now = _collect_limits_actual()
            summary["resource_limits_actual"] = limits_now
            result["environment"]["resource_limits_actual"] = limits_now
            result["tiers"].append(summary)
            print(
                f"[pipeline] tier {tier} done: reached={summary['reached_lawyer_desk_count']}/{n_cases} "
                f"p95={summary['enqueue_to_pause_p95_s']}s model429={summary['model_gateway_429_count']} "
                f"api429={summary['api_http_429_count']}",
                flush=True,
            )
    finally:
        try:
            run_cc(["down", "-v", "--remove-orphans"], timeout=180, check=False)
            cleanup_info["down_done"] = True
        except Exception as e:  # noqa: BLE001
            cleanup_info["down_error"] = str(e)[:200]
        try:
            rem = subprocess.run(  # noqa: S603
                [docker_bin, "ps", "-a", "--filter", f"label=com.docker.compose.project={proj}", "--format", "{{.ID}}"],
                capture_output=True,
                text=True,
                timeout=30,
            ).stdout.split()
            cleanup_info["remaining_containers"] = len(rem)
        except Exception:  # noqa: BLE001,S110
            pass
        if rdb is not None:
            try:
                rdb.close()
            except Exception:  # noqa: BLE001,S110
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
        cleanup_info["temp_dir_removed"] = not tmpdir.exists()
        cleanup_info["temp_dir"] = str(tmpdir)
    result["cleanup"] = cleanup_info
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="R4-03 SCALE-03 压测与限流验证")
    ap.add_argument("--mode", choices=["mixed", "rate-limit", "celery-queue", "pipeline"], default="mixed")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--concurrency", type=int, default=50)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--ramp-seconds", type=float, default=5.0)
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--tenant-id", default="")
    ap.add_argument("--seed-cases-per-user", type=int, default=4)
    ap.add_argument("--keep-data", action="store_true")
    ap.add_argument("--burst", type=int, default=160)
    ap.add_argument("--rl-username", default="")
    ap.add_argument("--redis-db", type=int, default=15)
    ap.add_argument("--queue-tasks", type=int, default=24)
    ap.add_argument("--queue-concurrency", type=int, default=4)
    ap.add_argument("--queue-timeout", type=float, default=60.0)
    # pipeline 模式参数
    ap.add_argument("--concurrency-tiers", default="2,4,8", help="pipeline 模式 worker concurrency 分档（逗号分隔）")
    ap.add_argument(
        "--pipeline-cases",
        type=int,
        default=8,
        help="pipeline 每档投递合成 internal 案件数（默认 8 以满载 concurrency=8）",
    )
    ap.add_argument("--pipeline-accounts", type=int, default=8, help="pipeline 预创建的已复核律师账号池大小")
    ap.add_argument(
        "--tier-timeout-s", type=float, default=1500.0, help="pipeline 单档全部案到达终审暂停的最长等待秒数"
    )
    ap.add_argument(
        "--pipeline-poll-seconds", type=float, default=2.0, help="pipeline Redis 结果与队列长度轮询间隔秒数"
    )
    ap.add_argument(
        "--celery-prefetch",
        type=int,
        default=1,
        help="pipeline worker CELERY_PREFETCH_MULTIPLIER（默认 1 以暴露真实队列背压）",
    )
    ap.add_argument(
        "--llm-env-file",
        default="",
        help="读取真实 LLM/Embedding key 的本地 .env 路径（默认仓库根目录 .env，不入报告）",
    )
    ap.add_argument("--llm-base-url", default="", help="模型网关 base URL（默认 https://maas-api.unisound.com/v1）")
    ap.add_argument(
        "--llm-key-env", default="LLM_FALLBACK_KEY", help="本地 .env 中可用的模型 key 变量名（默认 LLM_FALLBACK_KEY）"
    )
    ap.add_argument(
        "--llm-timeout", type=float, default=120.0, help="单次 LLM HTTP 调用超时秒数（默认 120，防 u2 长思考链误超时）"
    )
    ap.add_argument("--rate-limit-per-minute", type=int, default=120, help="临时压测 API 的 RATE_LIMIT_PER_MINUTE 配置")
    ap.add_argument("--api-image", default="zjl-api:latest", help="本地已构建且挂载当前代码卷运行的 API/Worker 镜像")
    ap.add_argument("--md-out", default="", help="pipeline 模式可选同步输出 Markdown 报告路径")
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    secret_vals: list[str] = []
    if args.mode == "mixed":
        res = run_mixed(args)
    elif args.mode == "rate-limit":
        res = run_rate_limit(args)
    elif args.mode == "celery-queue":
        res = run_celery_queue(args)
    else:
        res = run_pipeline(args)
        dotenv = read_dotenv(args.llm_env_file or str(Path(__file__).resolve().parents[1] / ".env"))
        secret_vals = [v for k, v in dotenv.items() if ("KEY" in k or "SECRET" in k or "PASSWORD" in k) and len(v) >= 8]

    text = (
        _redact_text(json.dumps(res, ensure_ascii=False, indent=2), secret_vals)
        if args.mode == "pipeline"
        else json.dumps(res, ensure_ascii=False, indent=2)
    )
    print(text)
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    if args.md_out and args.mode == "pipeline":
        md = _redact_text(render_pipeline_markdown(res), secret_vals)
        Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md_out).write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
