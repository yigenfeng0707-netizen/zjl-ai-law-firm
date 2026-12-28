"""R4-02 租户级交付冒烟脚本（SCALE-02 验收）

覆盖：健康检查 → 超管登录 → 当前租户上下文 → 审计哈希链完整 → 建客户/案件 →
跨租户越权负向探针（指定外来案件 ID 时必须返回 403/404）→ 审计再校验。

纯标准库实现，支持 Linux 宿主机与容器内执行。成功返回 0 并输出 JSON 结果。
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request


class SmokeClient:
    def __init__(self, base_url: str):
        base = base_url.rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError(f"仅允许 http/https 地址: {base}")
        self.base = base
        self.token: str | None = None

    def call(self, method: str, path: str, body: dict | None = None, auth: bool = True) -> tuple[int, dict]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json", "X-Request-Nonce": f"{time.time_ns():x}"}
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 已限定 http/https scheme
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw[:200]}


def main() -> int:
    ap = argparse.ArgumentParser(description="R4-02 租户级交付冒烟")
    ap.add_argument("--base-url", default="http://127.0.0.1:8799")
    ap.add_argument("--username", required=True, help="超管账号（须含 super_admin 角色）")
    ap.add_argument("--password", required=True)
    ap.add_argument("--foreign-case-id", default="", help="可选：另一个租户的案件 ID，用于验证 403/404 隔离")
    ap.add_argument("--cleanup-note", action="store_true", default=True)
    args = ap.parse_args()

    t0 = time.monotonic()
    c = SmokeClient(args.base_url)
    steps: dict = {}

    st, h = c.call("GET", "/api/v1/health", auth=False)
    assert st == 200, f"health 失败: {st} {h}"
    steps["health"] = "ok"

    st, b = c.call("POST", "/api/v1/auth/login", {"username": args.username, "password": args.password}, auth=False)
    assert st == 200, f"登录失败: {st} {b}"
    c.token = b["access_token"]
    steps["login"] = "ok"

    st, cur = c.call("GET", "/api/v1/tenants/current")
    assert st == 200 and cur.get("tenant_id"), f"/tenants/current 异常: {st} {cur}"
    steps["tenant_context"] = cur.get("acting_tenant_id", cur["tenant_id"])

    st, v1 = c.call("GET", "/api/v1/audit/verify")
    assert st == 200 and v1.get("intact") is True, f"审计链校验失败: {st} {v1}"
    steps["audit_chain_before"] = v1.get("verified")

    suffix = f"{int(time.time()) % 100000000}"
    st, cli = c.call("POST", "/api/v1/cases/clients", {"name": f"SMOKE客户-{suffix}", "is_enterprise": True})
    assert st in (200, 201), f"创建客户失败: {st} {cli}"
    st, case = c.call("POST", "/api/v1/cases", {"title": f"SMOKE冒烟案件-{suffix}", "client_id": cli["id"]})
    assert st in (200, 201), f"创建案件失败: {st} {case}"
    case_id = case["id"]
    steps["created_case_id"] = case_id

    st, detail = c.call("GET", f"/api/v1/cases/{case_id}")
    assert st == 200 and detail.get("id") == case_id and detail.get("case_no"), f"案件详情查询异常: {st} {detail}"
    steps["case_detail"] = "ok"

    if args.foreign_case_id:
        st, body = c.call("GET", f"/api/v1/cases/{args.foreign_case_id}")
        assert st in (403, 404), f"跨租户访问未拦截（0 绕过红线）: HTTP {st} {body}"
        steps["cross_tenant_blocked_http"] = st

    st, v2 = c.call("GET", "/api/v1/audit/verify")
    assert st == 200 and v2.get("intact") is True, f"冒烟后审计链校验失败: {v2}"
    steps["audit_chain_after"] = v2.get("verified")

    steps["duration_ms"] = round((time.monotonic() - t0) * 1000, 1)
    print(json.dumps({"ok": True, "steps": steps}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
