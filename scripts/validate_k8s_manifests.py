#!/usr/bin/env python3
"""R4-07 探针/PDB/资源/安全配置静态清单校验（纯本地 YAML 静态规则，无需 K8s 测试集群）。

检查范围：
- Deployment / StatefulSet 容器的 livenessProbe、readinessProbe、resources.requests/limits；
- 多副本（replicas >= 2）无状态工作负载是否有匹配的 PodDisruptionBudget（按 matchLabels 覆盖 selector 判定）；
- 镜像 tag 固定（禁止 :latest）；ConfigMap 安全项（TEST_USE_FAKE_REDIS="0"）；NetworkPolicy 与 Ingress TLS；
- 静态通过不等于已可上线：Secret 仍为占位符（需密钥管理器注入）、未做 kubectl apply dry-run 与测试集群实测均如实写入报告。

用法：
    python scripts/validate_k8s_manifests.py --out-json quality/reports/k8s_static_check_20261229.json
退出码：默认静态规则 error 数为 0 时返回 0；--require-ready（含 secret 占位不可直接 apply 判定）仅用于严格模式。
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "k8s" / "platform.yaml"
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet"}


def _labels_match(selector_match_labels: dict | None, pod_labels: dict) -> bool:
    if not selector_match_labels:
        return False
    return all(pod_labels.get(k) == v for k, v in selector_match_labels.items())


def validate_documents(docs: list[dict]) -> dict:
    docs = [d for d in docs if isinstance(d, dict) and d.get("kind")]
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []

    kinds = [d["kind"] for d in docs]
    workloads = [d for d in docs if d["kind"] in WORKLOAD_KINDS]
    pdbs = [d for d in docs if d["kind"] == "PodDisruptionBudget"]

    if not workloads:
        errors.append("未找到任何 Deployment/StatefulSet/DaemonSet 工作负载")

    for wl in workloads:
        meta = wl.get("metadata", {})
        wname = meta.get("name", "<unnamed>")
        spec = wl.get("spec", {}) or {}
        replicas = int(spec.get("replicas", 1) or 1)
        pod_spec = (spec.get("template", {}) or {}).get("spec", {}) or {}
        pod_labels = ((spec.get("template", {}) or {}).get("metadata", {}) or {}).get("labels", {}) or {}

        containers = pod_spec.get("containers", []) or []
        if not containers:
            errors.append(f"{wl['kind']}/{wname}: 未声明 containers")
            continue
        for c in containers:
            cname = c.get("name", "<container>")
            label = f"{wl['kind']}/{wname} container/{cname}"
            if not c.get("livenessProbe"):
                errors.append(f"{label}: 缺少 livenessProbe")
            if not c.get("readinessProbe"):
                errors.append(f"{label}: 缺少 readinessProbe")
            res = c.get("resources", {}) or {}
            if not (res.get("requests") and res.get("limits")):
                errors.append(f"{label}: 缺少 resources.requests 或 resources.limits")
            image = str(c.get("image", ""))
            if image.endswith(":latest") or ":" not in image.rsplit("/", 1)[-1]:
                errors.append(f"{label}: 镜像未固定版本 tag ({image})")
            if not (c.get("securityContext") or pod_spec.get("securityContext")):
                warnings.append(
                    f"{label}: 未声明 securityContext（建议按镜像实际用户配置 runAsNonRoot/runAsUser 后再强制）"
                )

        # PDB 覆盖检查（多副本工作负载）：selector.matchLabels 需覆盖 Pod labels，且不被空 selector {} 误匹配其它应用
        if replicas >= 2 and wl["kind"] != "StatefulSet":
            covered = False
            for pdb in pdbs:
                sel = ((pdb.get("spec", {}) or {}).get("selector", {}) or {}).get("matchLabels")
                if _labels_match(sel, pod_labels):
                    covered = True
                    if not (
                        (pdb.get("spec", {}) or {}).get("minAvailable")
                        or (pdb.get("spec", {}) or {}).get("maxUnavailable")
                    ):
                        errors.append(
                            f"PDB/{pdb.get('metadata', {}).get('name')}: 未配置 minAvailable 或 maxUnavailable"
                        )
            if not covered:
                errors.append(f"{wl['kind']}/{wname} (replicas={replicas}): 无匹配的 PodDisruptionBudget 覆盖")

    # ConfigMap 安全口径
    cm_envs: dict[str, str] = {}
    for d in docs:
        if d["kind"] == "ConfigMap":
            data = d.get("data", {}) or {}
            cm_envs.update({str(k): str(v) for k, v in data.items()})
    if cm_envs:
        if cm_envs.get("TEST_USE_FAKE_REDIS") != "0":
            errors.append('ConfigMap 缺少 TEST_USE_FAKE_REDIS="0"（限流/防重放必须走真实 Redis）')
        if cm_envs.get("ENV") not in (None, "production"):
            warnings.append(f"ConfigMap ENV={cm_envs.get('ENV')} 非 production")

    # NetworkPolicy 与 Ingress TLS
    if not any(d["kind"] == "NetworkPolicy" for d in docs):
        warnings.append("未声明 NetworkPolicy 网络隔离策略")
    for d in docs:
        if d["kind"] == "Ingress" and not ((d.get("spec", {}) or {}).get("tls")):
            warnings.append(f"Ingress/{d.get('metadata', {}).get('name')}: 未配置 spec.tls")

    # Secret 占位与密钥外置检查（如实记录，不把占位符当生产就绪）
    secret_placeholders = []
    for d in docs:
        if d["kind"] == "Secret":
            vals = {**(d.get("stringData", {}) or {}), **(d.get("data", {}) or {})}
            for k, v in vals.items():
                if isinstance(v, str) and ("REPLACE" in v.upper() or "CHANGE_ME" in v.upper()):
                    secret_placeholders.append(k)
    if secret_placeholders:
        notes.append(
            f"Secret 仍为占位符（{len(secret_placeholders)} 个键），集群 apply 前须由 ExternalSecrets/Vault 等注入真实密钥"
        )

    ready_static = not errors
    notes.append("本检查为本地 YAML 静态校验；未执行 kubectl apply --dry-run=client/server 与真实测试集群调度/压测验证")
    return {
        "overall": "PASS" if ready_static else "FAIL",
        "static_rules_passed": ready_static,
        "ready_for_production_apply": ready_static and not secret_placeholders,
        "summary": {
            "document_count": len(docs),
            "workload_count": len(workloads),
            "pdb_count": len(pdbs),
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
        "kinds": sorted(set(kinds)),
        "errors": errors,
        "warnings": warnings,
        "notes": notes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="R4-07 K8s 清单静态规则校验")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="K8s YAML 清单路径（支持多文档 ---）")
    parser.add_argument("--out-json", default=None, help="可选 JSON 报告输出路径")
    parser.add_argument(
        "--require-ready", action="store_true", help="Secret 占位未注入时也判非零退出（用于实际 apply 前门禁）"
    )
    args = parser.parse_args()

    text = Path(args.manifest).read_text(encoding="utf-8")
    docs = [d for d in yaml.safe_load_all(text) if d]
    report = validate_documents(docs)
    report["generated_at"] = datetime.now(UTC).isoformat()
    report["manifest"] = str(Path(args.manifest).resolve())

    if args.out_json:
        out = Path(args.out_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if not report["static_rules_passed"]:
        return 2
    if args.require_ready and not report["ready_for_production_apply"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
