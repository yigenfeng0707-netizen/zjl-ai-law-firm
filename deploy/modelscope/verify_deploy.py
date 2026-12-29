"""触发魔搭创空间重建并验证公网健康检查版本标识与首页资源，确认新镜像真正上线。"""

import argparse
import os
import time

from studio_api import http_json, openapi, studio_url

ACTIVE_STATES = {"Building", "Deploying", "Pending", "Queued", "Preparing", "Releasing"}
FAIL_STATES = {"Failed", "Error", "BuildFailed", "DeployFailed"}


def trigger_deploy(owner: str, repo: str, token: str) -> None:
    code, data = openapi("POST", f"/studios/{owner}/{repo}/deploy", token)
    d = data.get("data") if isinstance(data.get("data"), dict) else {}
    print(f"[ms] POST /deploy http={code} status={d.get('status')} body={str(data)[:200]}", flush=True)
    if code != 200:
        ucode, udata = http_json("PUT", f"https://www.modelscope.cn/api/v1/studio/{owner}/{repo}/reset_restart", token)
        print(f"[ms] fallback reset_restart http={ucode} body={str(udata)[:200]}", flush=True)


def check_health(owner: str, repo: str, expected_version: str) -> bool:
    url = f"{studio_url(owner, repo)}/api/v1/health"
    try:
        code, body = http_json("GET", url, timeout=15)
    except Exception as e:
        print(f"[ms] health probe error: {type(e).__name__}", flush=True)
        return False
    ver = body.get("version") if isinstance(body, dict) else None
    print(
        f"[ms] health http={code} status={body.get('status') if isinstance(body, dict) else None} version={ver}",
        flush=True,
    )
    if code == 200 and isinstance(body, dict) and ver == expected_version and body.get("status") == "ok":
        hcode, hbody = http_json("GET", f"{studio_url(owner, repo)}/", timeout=15)
        if hcode == 200 and "assets/index-" in str(hbody.get("raw", "")):
            return True
        print(f"[ms] homepage check http={hcode}", flush=True)
    return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--timeout-minutes", type=int, default=30)
    args = parser.parse_args()

    token = os.environ["MS_TOKEN"]
    trigger_deploy(args.owner, args.repo, token)

    deadline = time.time() + args.timeout_minutes * 60
    start = time.time()
    seen_active = False
    fallback_done = False
    last_status = ""
    time.sleep(20)

    while time.time() < deadline:
        try:
            code, data = openapi("GET", f"/studios/{args.owner}/{args.repo}", token)
            status = (data.get("data") or {}).get("status", "Unknown") if code == 200 else f"HTTP_{code}"
        except Exception as e:
            status = f"ERR_{type(e).__name__}"
        if status != last_status:
            print(f"[ms] studio status: {status} (elapsed {int(time.time() - start)}s)", flush=True)
            last_status = status

        if status in ACTIVE_STATES:
            seen_active = True
        if status in FAIL_STATES:
            raise SystemExit(f"[ms] studio entered failure state: {status}")

        if check_health(args.owner, args.repo, args.version):
            if seen_active or (time.time() - start) > 90:
                print(
                    f"[ms] SUCCESS: version {args.version} is live at {studio_url(args.owner, args.repo)}", flush=True
                )
                return

        if not fallback_done and (time.time() - start) > 150 and status == "Running" and not seen_active:
            fallback_done = True
            ucode, udata = http_json(
                "PUT", f"https://www.modelscope.cn/api/v1/studio/{args.owner}/{args.repo}/reset_restart", token
            )
            print(
                f"[ms] no active build observed after 150s; reset_restart http={ucode} {str(udata)[:160]}", flush=True
            )

        time.sleep(20)

    raise SystemExit(f"[ms] timed out waiting for version {args.version} (last status={last_status})")


if __name__ == "__main__":
    main()
