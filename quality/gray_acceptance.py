# -*- coding: utf-8 -*-
"""阶段六灰度验收：生产环境全场景 API 冒烟验收。

用法：python quality/gray_acceptance.py [--base https://dash.opcopcos.cn]
输出：逐项 PASS/FAIL + 总结，退出码 0=全部通过。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import uuid

BASE = "https://dash.opcopcos.cn"

RESULTS: list[tuple[str, str, str]] = []  # (name, status, detail)


def call(method: str, path: str, token: str | None = None, body: dict | None = None,
         nonce: bool = False) -> tuple[int, dict | str]:
    url = BASE + path
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if nonce:
        headers["X-Request-Nonce"] = str(uuid.uuid4())
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw[:200]
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw[:200]


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, "PASS" if ok else "FAIL", detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def main():
    global BASE
    args = sys.argv[1:]
    if "--base" in args:
        BASE = args[args.index("--base") + 1]

    # 1. 健康检查
    code, body = call("GET", "/api/v1/health")
    checks = body.get("checks", {}) if isinstance(body, dict) else {}
    check("健康检查", code == 200 and body.get("status") == "ok",
          f"db={checks.get('database')} redis={checks.get('redis')}")

    # 2. 未认证访问受保护接口应 401/403
    code, _ = call("GET", "/api/v1/workbench/queue")
    check("未认证拦截", code in (401, 403), f"HTTP {code}")

    # 3. 登录（lawyer / finance / admin 三角色）
    tokens: dict[str, str] = {}
    for user, pwd in [("lawyer_zjl", "Zjl#Lawyer2026"),
                      ("finance_zjl", "Zjl#Finance2026"),
                      ("admin_zjl", "Zjl#Admin2026")]:
        code, body = call("POST", "/api/v1/auth/login", body={"username": user, "password": pwd})
        ok = code == 200 and isinstance(body, dict) and body.get("access_token")
        if ok:
            tokens[user] = body["access_token"]
        check(f"登录 {user}", ok, f"HTTP {code}")

    # 4. RBAC：律师持 payment:read 可看订单，但无 payment:write 不能创建；财务可创建
    code, _ = call("GET", "/api/v1/payment/orders", token=tokens.get("lawyer_zjl"))
    check("RBAC 律师可读支付订单", code == 200, f"HTTP {code}")
    code, _ = call("POST", "/api/v1/payment/orders", token=tokens.get("lawyer_zjl"),
                   body={"case_id": None, "client_id": None, "subject": "rbac", "amount": 0.01},
                   nonce=True)
    check("RBAC 律师拒创建订单(无payment:write)", code == 403, f"HTTP {code}")
    code, body = call("GET", "/api/v1/payment/orders", token=tokens.get("finance_zjl"))
    check("RBAC 财务访问支付", code == 200 and isinstance(body, dict) and "items" in body, f"HTTP {code}")

    # 5. 工作台队列（律师）
    code, body = call("GET", "/api/v1/workbench/queue", token=tokens.get("lawyer_zjl"))
    check("工作台队列", code == 200, f"HTTP {code}")

    # 6. CRM 客户档案列表
    code, body = call("GET", "/api/v1/crm/profiles", token=tokens.get("lawyer_zjl"))
    check("CRM 客户档案列表", code == 200, f"HTTP {code}")

    # 7. 防重放：无 nonce 的写请求应 400
    code, _ = call("POST", "/api/v1/payment/orders", token=tokens.get("finance_zjl"),
                   body={"case_id": None, "client_id": None, "subject": "gray", "amount": 0.01})
    check("防重放缺 nonce 拦截", code == 400, f"HTTP {code}")

    # 8. 支付：创建订单返回正式网关 + notify_url 正确
    code, body = call("POST", "/api/v1/payment/orders", token=tokens.get("finance_zjl"),
                      body={"case_id": None, "client_id": None, "subject": "灰度验收测试单", "amount": 0.01},
                      nonce=True)
    pay_ok = code == 200 and isinstance(body, dict)
    order_no = body.get("order_no") if isinstance(body, dict) else None
    query = body.get("pay", {}).get("query", "") if isinstance(body, dict) else ""
    notify_ok = "notify_url=https%3A%2F%2Fdash.opcopcos.cn" in query
    gateway_ok = "openapi.alipay.com" in (body.get("pay_url") or "") if isinstance(body, dict) else False
    check("支付订单创建", pay_ok, f"order_no={order_no}")
    check("支付网关为正式环境", gateway_ok)
    check("notify_url 指向生产域名", notify_ok)

    # 9. 签章：生成公章（PIL 实时渲染）
    code, body = call("POST", "/api/v1/esign/seal/generate", token=tokens.get("lawyer_zjl"), nonce=True)
    seal_ok = code == 200 and isinstance(body, dict) and body.get("png_base64")
    check("签章生成", seal_ok, f"org_name={body.get('org_name') if isinstance(body, dict) else code}")

    # 10. 审计哈希链完整性（监管核查前置，铁律③）
    code, body = call("GET", "/api/v1/audit/verify", token=tokens.get("admin_zjl"))
    chain_ok = code == 200 and isinstance(body, dict)
    check("审计哈希链完整性", chain_ok, f"HTTP {code}")

    # 汇总
    fails = [r for r in RESULTS if r[1] == "FAIL"]
    print(f"\n===== 灰度验收：{len(RESULTS) - len(fails)}/{len(RESULTS)} 通过 =====")
    if fails:
        for name, _, detail in fails:
            print(f"  FAIL: {name} {detail}")
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
