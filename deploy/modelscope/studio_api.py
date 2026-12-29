"""ModelScope 创空间 OpenAPI 轻量客户端（仅标准库）。"""

import json
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
OPENAPI = "https://modelscope.cn/openapi/v1"


def http_json(method: str, url: str, token: str | None = None, body: dict | None = None, timeout: int = 30):
    headers = {"User-Agent": UA}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if not url.startswith("https://"):
        raise ValueError("only https URLs are allowed")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"raw": raw}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw[:500]}


def openapi(method: str, path: str, token: str, body: dict | None = None):
    return http_json(method, f"{OPENAPI}{path}", token=token, body=body)


def studio_url(owner: str, repo: str) -> str:
    return f"https://{owner}-{repo}.ms.show"
