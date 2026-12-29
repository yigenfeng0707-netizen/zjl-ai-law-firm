"""组装魔搭创空间部署目录（供 GitHub Actions 与本地构建共用）。"""

import argparse
import os
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--out", required=True)
    parser.add_argument("--version", default=os.getenv("GITHUB_SHA", "local-dev"))
    args = parser.parse_args()

    root = Path(args.repo_root).resolve()
    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    for d in ("backend", "orchestrator", "worker", "alembic"):
        shutil.copytree(root / d, out / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    for f in ("pyproject.toml", "README.md", "alembic.ini"):
        shutil.copy2(root / f, out / f)

    dist = root / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit(f"frontend build missing: {dist / 'index.html'}")
    shutil.copytree(dist, out / "web_dist")

    shutil.copytree(root / "deploy" / "modelscope", out / "deploy" / "modelscope")
    (out / "deploy_version.txt").write_text(args.version + "\n", encoding="utf-8")
    (out / "Dockerfile").write_text(
        (root / "deploy" / "modelscope" / "Dockerfile").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (out / "ms_deploy.json").write_text(
        (root / "deploy" / "modelscope" / "ms_deploy.json").read_text(encoding="utf-8"), encoding="utf-8"
    )

    # 确保 shell 脚本为 LF 换行
    sh = out / "deploy" / "modelscope" / "entrypoint.sh"
    sh.write_bytes(sh.read_bytes().replace(b"\r\n", b"\n"))
    print(f"assembled {out} (version={args.version})")


if __name__ == "__main__":
    main()
