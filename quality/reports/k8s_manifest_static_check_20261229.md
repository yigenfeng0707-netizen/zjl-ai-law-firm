# R4-07 K8s 清单静态校验报告（探针 / PDB / 资源 / 安全口径）

- 日期：2026-12-29
- 校验对象：`k8s/platform.yaml`（14 个 YAML 资源文档）
- 校验工具：`scripts/validate_k8s_manifests.py`（纯本地 YAML 静态规则检查，无需集群）
- 机器可读证据：`quality/reports/k8s_static_check_20261229.json`

## 1. 静态校验结论

- **静态规则结果：`PASS`**（`static_rules_passed=true`，error 数 **0**）。
- **是否可直接用于生产集群 apply：`ready_for_production_apply=false`**——原因是 `Secret/zjl-platform-secrets` 中 7 个敏感键仍为 `REPLACE_VIA_SECRETS_MANAGER` 占位符（按安全要求必须由 ExternalSecrets / Vault / 密钥管理服务在部署时注入，绝不在仓库写明文密钥），这是预期设计而非缺陷。
- 诚实告警（warning 3 条）：`postgres`、`redis`、`api` 三个容器未强制声明 `securityContext`（建议上线前按镜像实际非 root 用户配置 `runAsNonRoot` / `runAsUser`；官方 PG 镜像入口默认走 gosu 降权，未实测目标集群前不盲目硬编码）。

## 2. 本轮补齐的清单缺口

| 位置 | 补齐前缺口 | 本轮修改 |
|---|---|---|
| `ConfigMap/zjl-platform-config` | 未显式声明 `TEST_USE_FAKE_REDIS`（依赖代码默认）与连接池/预取参数 | 显式补 `TEST_USE_FAKE_REDIS: "0"`（限流/防重放强制真实 Redis）、`DB_POOL_SIZE: "12"`、`DB_MAX_OVERFLOW: "8"`（3 副本 API 最多占 60 连接，适配默认 PG `max_connections=100`）、`CELERY_PREFETCH_MULTIPLIER: "8"`（R4-03 队列实测调优值） |
| `Deployment/zjl-redis` | 缺少 liveness/readiness 探针 | 补 `redis-cli ping` 存活与就绪探针 |
| `PodDisruptionBudget`（新增资源） | `zjl-api` 为 3 副本多副本无状态服务（HPA `minReplicas=3`）但原清单无 PDB，节点维护/驱逐时存在全不可用风险 | 新增 `zjl-api-pdb`：`minAvailable: 2`，selector 匹配 `app: zjl-api` |

## 3. 外部依赖边界（不假完成）

以下 R4-07 验收项依赖外部资源，本轮未执行、TODO 不勾 `[x]`：
1. 可用 K8s 测试集群上的 `kubectl apply --dry-run=client/server` 与实际 `apply` 通过；
2. 集群内 Secret 注入后的 Pod 启动、探针通过、PDB 在节点排水演练中生效；
3. 集群内压测/探针高负载验证与是否将 K8s 作为生产默认形态的评审决策（按 SPEC 既定原则，生产默认仍为 Compose 单机/单机多实例交付，K8s 仅条件项验证）。
