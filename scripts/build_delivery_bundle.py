"""R4-02 标准交付包打包器（SCALE-02）

从当前工作树生成干净交付 zip：
- 仅包含运行/部署所需文件（排除 .env、密钥、.git、测试临时库、__pycache__、既有 .venv 等）；
- 可选包含前端预构建产物 frontend/dist（默认若存在则包含，便于目标机免 Node 构建）；
- 包内生成 MANIFEST.sha256 逐文件哈希清单，供目标机部署前校验完整性。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

INCLUDE_PATHS = (
    ".env.example",
    "pyproject.toml",
    "README.md",
    "alembic.ini",
    "docker-compose.prod.yml",
    "alembic",
    "backend",
    "orchestrator",
    "worker",
    "infra/docker",
    "infra/postgres",
    "ops/deploy",
    "ops/backup",
    "scripts/provision_tenant.py",
    "docs/ops/DELIVERY_SOP.md",
)
EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules"}


def _iter_files(root: Path, include_dist: bool):
    for rel in INCLUDE_PATHS:
        p = root / rel
        if not p.exists():
            continue
        candidates = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
        for f in candidates:
            rel_posix = f.relative_to(root).as_posix()
            parts = set(f.relative_to(root).parts)
            if parts & EXCLUDE_DIRS or (f.name.startswith(".env") and f.name != ".env.example"):
                continue
            yield rel_posix, f
    if include_dist and (root / "frontend" / "dist").exists():
        for f in sorted((root / "frontend" / "dist").rglob("*")):
            if f.is_file():
                yield f.relative_to(root).as_posix(), f


def build_bundle(out_path: Path, include_dist: bool = True) -> dict:
    root = Path(__file__).resolve().parents[1]
    files = list(_iter_files(root, include_dist))
    contents: dict[str, bytes] = {}
    for rel, f in files:
        data = f.read_bytes()
        if rel.endswith(".sh"):
            data = data.replace(b"\r\n", b"\n")
        contents[rel] = data
    manifest: dict[str, str] = {rel: hashlib.sha256(b).hexdigest() for rel, b in contents.items()}

    meta = {
        "name": out_path.name,
        "built_at_utc": datetime.now(UTC).isoformat(),
        "file_count": len(files),
        "include_frontend_dist": include_dist and (root / "frontend" / "dist").exists(),
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel, data in contents.items():
            zf.writestr(rel, data)
        zf.writestr("MANIFEST.sha256", "\n".join(f"{v}  {k}" for k, v in sorted(manifest.items())) + "\n")
        zf.writestr("BUNDLE_INFO.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    bundle_sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
    return {**meta, "path": str(out_path), "size_bytes": out_path.stat().st_size, "sha256": bundle_sha}


def main() -> int:
    ap = argparse.ArgumentParser(description="打包标准交付 zip")
    ap.add_argument("--out", default="", help="输出 zip 路径（默认 quality/releases/zjl-delivery-<时间戳>.zip）")
    ap.add_argument("--no-dist", action="store_true", help="不包含预构建前端 dist（目标机需 Node 构建）")
    args = ap.parse_args()
    root = Path(__file__).resolve().parents[1]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(args.out) if args.out else root / "quality" / "releases" / f"zjl-delivery-{ts}.zip"
    print(json.dumps(build_bundle(out, not args.no_dist), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
