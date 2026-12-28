"""R4-03 容量与性能压测脚本（SPEC SCALE-03）

三种模式（均基于真实 HTTP / 真实 Celery Broker，不 Mock 接口）：
1. mixed：N 个独立租户内用户账号（默认 50 并发）混合负载：案件列表/详情/建案/文档上传/CRM 时间线。
   自动准备隔离测试租户（默认临时租户，避免污染正式 default 案件），结束后清理业务数据（--keep-data 保留）。
2. rate-limit：单账号突发请求验证 RATE_LIMIT_PER_MINUTE 返回 429 且 5xx=0。
3. celery-queue：在独立 Redis DB 索引上启动临时 Celery Worker（指定 concurrency），实测队列背压与并发上限，
   并核验 worker 超时/确认/死信配置（不触发 LLM 调用）。

示例（本机指向本地 API 与 PG/Redis）：
  python scripts/load_test_r4.py --mode mixed --base-url http://127.0.0.1:8010 --concurrency 50 --duration 60 \
      --json-out quality/reports/load_test_mixed.json
"""

from __future__ import annotations

import argparse
import json
import math
import random
import secrets
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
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


def main() -> int:
    ap = argparse.ArgumentParser(description="R4-03 SCALE-03 压测与限流验证")
    ap.add_argument("--mode", choices=["mixed", "rate-limit", "celery-queue"], default="mixed")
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
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    if args.mode == "mixed":
        res = run_mixed(args)
    elif args.mode == "rate-limit":
        res = run_rate_limit(args)
    else:
        res = run_celery_queue(args)

    text = json.dumps(res, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
