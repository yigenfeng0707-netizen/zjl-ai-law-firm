# 紫荆莲AI律所 —— 生产级开发计划（阶段一：基础工程底座）

## Context（为什么做、做到什么）

工作区现有唯一基准文档《生产级全自动AI律所 SPEC V1.0》，要求按"国内合规最高标、可审计、零幻觉放行、律师终审闭环"建设全自动化AI法律服务平台。SPEC 明确阶段一（基础工程底座）为 P0、必须最先完成，且技术栈固定、无自定义权限。本计划落地阶段一全部内容，并为阶段二（16 Agent + LangGraph 编排）预埋标准接口，确保后续可直接接续开发。

本机环境侦察确认：Python 3.11 可用，FastAPI/LangGraph/SQLAlchemy/Celery 等核心依赖已装，Docker Desktop 就绪；缺口仅 langchain 主包系列与 pgvector。整体技术路线可行，无需降级方案。

## 技术决策

1. **范围**：阶段一底座完整落地（环境/部署、数据库、权限安全、审计），另加 LangGraph 编排骨架 + 模型路由层抽象 + 最小验证图，证明阶段二可接续。前端本期不做。
2. **解释器**：SPEC 固定 Python 3.11，venv 显式使用 `C:\Users\52637\.local\bin\python3.11.exe`，依赖用 uv 管理。
3. **模型层**：抽象为"模型路由层"，OpenAI 兼容协议，默认端点取环境变量 `ZAI_BUSINESS_BASE_URL` + `CUSTOM_API_KEY`；涉密任务预留本地模型适配位（Ollama）。密钥只走 `.env`，不入库不入库不进 git。
4. **基础设施**：先写 docker-compose（PG16+pgvector / Redis / MinIO），实施时尝试 `docker compose up`，守护进程未运行则降级为"配置就绪、附启动说明"。
5. **铁律前置**：SPEC 第四章 8 条铁律中可在阶段一落地的（AI 输出免责声明盖章、审计不可篡改、涉密字段加密）直接编码进中间件与数据层。

## 项目结构（monorepo）

```
紫荆莲AI律所/
├── docker-compose.yml            # PG16+pgvector / Redis / MinIO + 健康检查
├── k8s/                          # 生产 K8s 清单（命名空间/网络策略/资源限制）
├── .github/workflows/ci.yml      # CI/CD：lint→test→build→镜像
├── .env.example                  # 配置模板（无真密钥）
├── pyproject.toml                # uv 管理，锁 Python 3.11
├── backend/app/
│   ├── main.py                   # FastAPI 入口 + 中间件链
│   ├── core/                     # 配置(pydantic-settings)、异常、幂等键
│   ├── db/                       # 会话、base、pgvector 扩展
│   ├── models/                   # ORM：RBAC、案件、审计、文档
│   ├── schemas/                  # Pydantic DTO
│   ├── api/v1/                   # 认证、案件、审计、健康检查端点
│   ├── security/                 # JWT(签发/刷新/吊销)、登录锁定、CSRF、限流、防重放
│   ├── rbac/                     # 9 大角色 + 权限矩阵 + 行级数据权限
│   ├── audit/                    # 哈希链式不可篡改审计日志 + 写入中间件
│   ├── crypto/                   # AES 字段加密/脱敏、密钥轮换接口、三级数据分级
│   └── disclaimer.py             # 铁律①：AI 输出统一免责声明盖章
├── orchestrator/                 # LangGraph 编排（阶段二入口）
│   ├── graph.py                  # 最小验证图（2 节点）+ PG checkpoint 持久化
│   ├── checkpoint.py             # 断点续跑 / 幂等 / 超时 / 重试封装
│   └── model_router.py           # 模型路由层（低/中/高复杂度 + 涉密私有化）
├── worker/                       # Celery worker + 死信队列
├── alembic/versions/             # 版本化迁移（向后兼容）
└── tests/                        # 单元(SQLite 可跑) + 集成(需 docker)
```

## 阶段一交付清单（逐条对 SPEC）

**1. 环境&部署底座**：uv 依赖锁定；docker-compose 一键拉起全套服务；K8s 生产清单；GitHub Actions 流水线；`.env` + 密钥私有化模板与轮换接口。

**2. 数据库生产级落地**：Alembic 初始迁移（RBAC 全表、案件、审计日志、文档、向量列）；索引与外键约束；pgvector 扩展与 HNSW/IVFFlat 索引；备份与恢复演练脚本；涉密字段入库前 AES 加密。

**3. 权限&安全体系**：RBAC 9 角色 + 权限矩阵；行级数据权限（客户/律师/财务/QA 数据隔离，通过 case_members 表 + 查询拦截器）；JWT 签发/刷新/Redis 吊销；登录失败锁定；接口限流、防重放（nonce + 时间窗）、CSRF；哈希链审计日志（前条哈希链接，防篡改可验证）。

**4. 阶段二预埋**：LangGraph 最小图 + Postgres checkpoint（重启不丢状态）；模型路由层抽象（复杂度分流配置，涉密走本地）；Celery worker 与死信队列骨架。

## 复用与对齐

- 直接复用本机已装依赖（FastAPI/LangGraph/SQLAlchemy/Alembic/Celery/pytest），仅补装 `langchain`、`langchain-openai`、`pgvector`、`cryptography`、`passlib`、`python-jose`、`httpx`。
- 所有命名对齐 SPEC 术语（Intake/Conflict/Triage 等 16 Agent 名称、三级数据分级、P0-P2 告警级别），保证阶段二文档与代码无缝衔接。

## 验证方式（实施后逐项跑通）

1. `uv sync` 安装依赖，`python -m pytest tests/unit` 全绿（SQLite 环境可跑）。
2. `docker compose up -d` → `alembic upgrade head` → 验证 pgvector 扩展与向量索引建成功。
3. 启动 FastAPI：`GET /health` 正常；注册/登录流；越权访问返回 403；限流触发 429；审计日志写入且哈希链验证通过。
4. 涉密字段写入后用 SQL 直查为密文，应用层解密正确。
5. LangGraph 最小图跑两次：模拟中断后断点续跑恢复状态一致；模型路由层按配置分流到不同档位（Mock 模式下无需真实密钥）。
6. 集成测试 `pytest tests/integration`（需 docker，守护进程未跑则跳过并说明）。

## 风险与限制

- Docker Desktop 守护进程状态未确认：实施时若未启动，基础设施降级为"配置就绪 + 启动说明"，不阻塞代码与单元测试。
- SPEC 第四章全部 8 条铁律中涉及 Agent 输出拦截的部分（幻觉拦截、失效法条拦截）属阶段二/三，本期仅落地可前置的 3 条，其余在后续阶段补齐。
- 真实 LLM 联调需您提供可用密钥/确认 z.ai 网关可用；本期模型层以 Mock 适配器验证路由逻辑。