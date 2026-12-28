"""R4-02 一键租户开通脚本（SCALE-01/SCALE-02）

通过平台 REST API 幂等开通租户（含初始管理员、配额、租户级配置覆盖），输出 JSON 开通回执。
纯标准库实现（urllib），可运行在宿主机或 zjl-api 容器内。

示例：
  python scripts/provision_tenant.py \
      --base-url http://127.0.0.1:8799 --username admin_zjl --password "$ADMIN_PWD" \
      --tenant-id firm_hangzhou --name "杭州某某律师事务所" \
      --admin-username firm2_admin --admin-password "$FIRM2_ADMIN_PWD" \
      --admin-email admin@firm2.example.cn \
      --max-cases 500 --max-users 30 \
      --config-file tenant_config.example.json --out receipt.json

无初始管理员参数时，仅创建/更新租户配置（管理员可后续在租户内创建或重跑补配）。
"""

from __future__ import annotations

import argparse
import json
import secrets
import urllib.error
import urllib.request
from pathlib import Path


def _http(
    base_url: str, method: str, path: str, body: dict | None = None, token: str | None = None
) -> tuple[int, dict]:
    base = base_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise SystemExit(f"仅允许 http/https 地址: {base}")
    url = base + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {
        "Content-Type": "application/json",
        # 平台防重放要求非公开写请求携带每次唯一的 X-Request-Nonce
        "X-Request-Nonce": secrets.token_hex(16),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 上方已校验 http/https
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 已限定 http/https scheme
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:500]}
    except urllib.error.URLError as e:
        raise SystemExit(f"无法连接 API {url}: {e.reason}") from None


def _login(base_url: str, username: str, password: str) -> str:
    code, body = _http(base_url, "POST", "/api/v1/auth/login", {"username": username, "password": password})
    if code != 200 or "access_token" not in body:
        raise SystemExit(f"超管登录失败 HTTP {code}: {body}")
    return body["access_token"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="紫荆莲AI律所 租户一键开通")
    p.add_argument("--base-url", default="http://127.0.0.1:8799", help="API 基础地址")
    p.add_argument("--token", default="", help="超管 Access Token（优先于用户名密码登录）")
    p.add_argument("--username", default="", help="超管用户名")
    p.add_argument("--password", default="", help="超管密码")
    p.add_argument("--tenant-id", required=True, help="租户 slug（字母数字开头，含 _-，1-64 位）")
    p.add_argument("--name", required=True, help="律所/租户名称")
    p.add_argument("--admin-username", default="")
    p.add_argument("--admin-password", default="")
    p.add_argument("--admin-email", default="")
    p.add_argument("--max-cases", type=int, default=0)
    p.add_argument("--max-users", type=int, default=0)
    p.add_argument("--config-file", default="", help="租户级配置覆盖 JSON 文件路径")
    p.add_argument("--out", default="", help="开通回执 JSON 输出路径")
    args = p.parse_args(argv)

    token = args.token
    if not token:
        if not (args.username and args.password):
            raise SystemExit("须提供 --token 或同时提供 --username/--password")
        token = _login(args.base_url, args.username, args.password)

    config: dict = {}
    if args.config_file:
        config = json.loads(Path(args.config_file).read_text(encoding="utf-8"))

    code, existing = _http(f"{args.base_url.rstrip('/')}/api/v1", "GET", f"/tenants/{args.tenant_id}", token=token)
    if code not in (200, 404):
        raise SystemExit(f"查询租户失败 HTTP {code}: {existing}")

    created = False
    admin_id = None
    if code == 404:
        payload: dict = {
            "tenant_id": args.tenant_id,
            "name": args.name,
            "max_cases": args.max_cases,
            "max_users": args.max_users,
        }
        if config:
            payload["config"] = config
        if args.admin_username:
            if not (args.admin_password and args.admin_email):
                raise SystemExit("指定 --admin-username 时必须同时提供 --admin-password 与 --admin-email")
            payload["admin"] = {
                "username": args.admin_username,
                "password": args.admin_password,
                "email": args.admin_email,
            }
        c2, body = _http(args.base_url.rstrip("/") + "/api/v1", "POST", "/tenants", payload, token=token)
        if c2 != 200:
            raise SystemExit(f"创建租户失败 HTTP {c2}: {body}")
        created = True
        admin_id = body.get("admin_user_id")
        result_tenant = body.get("tenant", {})
    else:
        # 幂等：已存在则按需更新名称/配额/配置覆盖（不重置既有管理员密码）
        patch: dict = {}
        if args.name and existing.get("name") != args.name:
            patch["name"] = args.name
        if existing.get("max_cases") != args.max_cases:
            patch["max_cases"] = args.max_cases
        if existing.get("max_users") != args.max_users:
            patch["max_users"] = args.max_users
        if config:
            patch["config"] = config
        if patch:
            c3, body = _http(
                args.base_url.rstrip("/") + "/api/v1", "PATCH", f"/tenants/{args.tenant_id}", patch, token=token
            )
            if c3 != 200:
                raise SystemExit(f"更新既有租户配置失败 HTTP {c3}: {body}")
            result_tenant = body
        else:
            result_tenant = existing

    receipt = {
        "ok": True,
        "created": created,
        "tenant_id": args.tenant_id,
        "name": result_tenant.get("name", args.name),
        "status": result_tenant.get("status", "active"),
        "admin_user_id": admin_id,
        "admin_username": args.admin_username if admin_id else None,
        "manual_followups": [
            "通知初始管理员登录后绑定 MFA（强制安全基线）",
            "确认 SEAL_ORG_NAME / SEAL_NO 真实备案信息（当前演示样章无法律效力）",
            "配置真实支付商户密钥（未配置则支付宝为 mock 模式）",
            "确认真实 LLM / Embedding 端点可用且向量空间一致",
            "完成九项开通检查单（见 docs/ops/DELIVERY_SOP.md）",
        ],
    }
    text = json.dumps(receipt, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
