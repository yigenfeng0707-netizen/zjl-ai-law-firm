"""确保魔搭 Docker 创空间存在、公开可见，并同步运行密钥（不打印密钥值）。"""

import argparse
import json
import os
import sys
import time

from studio_api import openapi


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--name", default="紫荆莲AI律所")
    args = parser.parse_args()

    token = os.environ["MS_TOKEN"]
    base = f"/studios/{args.owner}/{args.repo}"
    code, data = openapi("GET", base, token)
    if code == 404:
        payload = {
            "owner": args.owner,
            "repo_name": args.repo,
            "sdk_type": "docker",
            "visibility": "public",
            "display_name": args.name,
        }
        code, data = openapi("POST", "/studios", token, body=payload)
        if code not in (200, 201):
            payload.pop("display_name", None)
            code, data = openapi("POST", "/studios", token, body=payload)
        print(
            f"[ms] create studio http={code} status={data.get('data', {}).get('status') if isinstance(data.get('data'), dict) else data}",
            flush=True,
        )
        if code not in (200, 201):
            raise SystemExit(f"create studio failed: http={code} body={data}")
        time.sleep(20)
    elif code == 200:
        print(f"[ms] studio exists status={data.get('data', {}).get('status')}", flush=True)
    else:
        raise SystemExit(f"get studio failed: http={code} body={data}")

    code, data = openapi("GET", base, token)
    info = data.get("data") or {}
    if code == 200 and info.get("visibility") != "public":
        ucode, udata = openapi("PUT", base, token, body={"visibility": "public"})
        print(
            f"[ms] set visibility public http={ucode} -> {udata.get('data', {}).get('visibility') if isinstance(udata.get('data'), dict) else ''}",
            flush=True,
        )

    raw_secrets = os.environ.get("STUDIO_SECRETS_JSON", "").strip()
    if raw_secrets:
        secrets_map = json.loads(raw_secrets)
        code, data = openapi("GET", f"{base}/secrets", token)
        existing: set[str] = set()
        if code == 200 and isinstance(data.get("data"), dict):
            existing = {s.get("key") for s in data["data"].get("secrets", [])}
        for key, value in secrets_map.items():
            if not key or value is None or str(value) == "":
                continue
            method = "PUT" if key in existing else "POST"
            scode, sdata = openapi(method, f"{base}/secrets", token, body={"key": key, "value": str(value)})
            print(f"[ms] secret {method} {key} http={scode}", flush=True)
            if scode not in (200, 201, 204):
                raise SystemExit(f"sync secret {key} failed: http={scode} body={sdata}")
    else:
        print("[ms] STUDIO_SECRETS_JSON empty, skip secret sync", flush=True)
        sys.exit(0)


if __name__ == "__main__":
    main()
