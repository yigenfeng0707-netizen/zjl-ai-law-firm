"""魔搭创空间保活与自愈：休眠/停止/异常时触发部署，Running 时探测健康，构建中绝不打断。"""

import os
import sys
import time

from studio_api import http_json, openapi, studio_url

HEAL_STATES = {"Sleeping", "Stopped", "Paused", "Failed", "Error"}
BUSY_STATES = {"Building", "Deploying", "Pending", "Queued", "Preparing", "Releasing"}


def main() -> int:
    owner = os.environ.get("MS_OWNER") or "gsym236998"
    repo = os.environ.get("MS_REPO_NAME") or "zjl-ai-law-firm"
    token = os.environ.get("MS_TOKEN", "")
    if not token:
        print("missing MS_TOKEN", flush=True)
        return 1

    code, data = openapi("GET", f"/studios/{owner}/{repo}", token)
    status = (data.get("data") or {}).get("status", "Unknown") if code == 200 else f"HTTP_{code}"
    print(f"[keepalive] studio status={status}", flush=True)

    if status in BUSY_STATES:
        print("[keepalive] build/deploy in progress, skip", flush=True)
        return 0

    if status == "Running":
        for attempt in range(2):
            hcode, body = http_json("GET", f"{studio_url(owner, repo)}/api/v1/health", timeout=30)
            print(
                f"[keepalive] health attempt {attempt + 1}: http={hcode} status={body.get('status') if isinstance(body, dict) else None}",
                flush=True,
            )
            if hcode == 200:
                return 0
            time.sleep(15)

    if status != "Running" and status not in HEAL_STATES:
        print(f"[keepalive] state {status} is not a known idle/failed state, skip", flush=True)
        return 0

    print("[keepalive] triggering self-heal deploy", flush=True)
    dcode, ddata = openapi("POST", f"/studios/{owner}/{repo}/deploy", token)
    print(f"[keepalive] deploy http={dcode} body={str(ddata)[:160]}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
