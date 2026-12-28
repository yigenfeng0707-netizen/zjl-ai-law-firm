# R3-02 上传入卷 & R3-04 客户门户 本地验收与迁移回滚记录

日期：2026-12-28
环境：Windows 11 + Docker（临时 `pgvector/pgvector:pg16` + `redis:7-alpine` + 本机 `zjl-minio`），Python 3.11 `.venv`

## 1. 迁移与回滚验证（PG16 实测）

迁移：`alembic/versions/0011_r3_evidence_portal.py`（Revision `0011_r3_evidence_portal`，Revises `0010_r3_ops_workbench`）
- 新增表：`evidence_items`（证据清单 + OCR 进度/置信度/结构化 JSON/重试次数/错误信息）、`client_portal_accounts`（客户角色用户 ↔ 客户档案绑定，唯一约束 `uq_portal_user_client`）。
- 实测命令：
  1. 临时 PG16 容器（映射 `localhost:55432`）执行 `alembic upgrade head`：全链 `0001_initial → 0011_r3_evidence_portal` 成功。
  2. `alembic downgrade 0010_r3_ops_workbench` → 成功删除两张新表（不影响既有表数据）。
  3. 再次 `alembic upgrade head` → 成功；`alembic heads` / `current` 均为单一 head `0011_r3_evidence_portal`。
- 回滚影响说明：回滚 `0011` 仅丢弃入卷任务元数据与门户账号绑定关系，**不删除** MinIO 加密原件、`case_documents` 或业务案件数据；回滚应用镜像至 `0010` 对应代码前应先执行 `alembic downgrade 0010_r3_ops_workbench`。`portal:access` 权限由启动时 `seed_rbac` 幂等写入（回滚旧代码后该多余权限点无对应路由，无越权风险）。

## 2. 自动化测试

- 新增单测：`tests/unit/test_evidence_ingest.py`（8 例）、`tests/unit/test_client_portal.py`（2 例），覆盖：
  - 图片（PNG）上传入卷 + 要素抽取 + 脱敏（手机号不落明文 OCR 摘要）+ 原件下载。
  - 内嵌文本 PDF（真实 `pypdfium2` 提取，不调 OCR）与扫描 PDF（PIL 生成无文本层 PDF → 真实 `pypdfium2` 渲染 → OCR）各 1 例入卷成功。
  - 低置信度标记 `needs_review`、OCR 失败落库 `failed` → 重试仍失败保持 failed → 引擎恢复后重试成功、`attempts` 递增；非 failed 重试返回 409。
  - 越权下载原件 403（其他承办律师、非成员客户角色），越权上传/列表/详情/重试 403；伪造扩展名魔数拦截 400。
  - 客户门户：仅 `client` 角色持 `portal:access`（律师访问 403）；绑定/解绑；客户仅见本人绑定案件进度里程碑；草稿与内部批注不可见、终审文书可查看下载、终审后再修改哈希失效立即不可见；支付记录隔离；越权访问返回 403/404；业务审计动作（`PORTAL_CASE_VIEW` / `PORTAL_DOC_DOWNLOAD` / `PORTAL_CASE_ACCESS_DENIED`）入库。
- 全量单测：`pytest tests/unit -m unit --cov=backend --cov=orchestrator` → **250 passed，覆盖率 82.03%**（门槛 70%）。
- PG16 集成测试：`pytest tests/integration -m integration`（PG16 临时容器 + Redis）→ **9 passed**。
- CI 门禁：`ruff check backend orchestrator worker`、`ruff format --check backend orchestrator worker` 全通过；`frontend` `npm run build`（`tsc -b && vite build`）与 `oxlint`（0 error）通过。

## 3. 真实 MinIO + 真实 Windows OCR 端到端验证

本机启动 `zjl-minio`（`localhost:9000`），使用 `minio_store.put_encrypted` / `get_decrypted` 对生成的中文借条 PNG（24,295 B）与扫描 PDF（25,131 B）做 AES 加密上传与解密回读：字节级完全一致（`MINIO_ROUNDTRIP_OK 24295 25131`）。

真实 `recognize_image`（Windows.Media.Ocr 离线引擎）对两种介质的识别结果一致：
```
借条
甲方：张伟  乙方：李静
借款金额人民币50000元整
借款日期2026年05月01日
```
- 图片与扫描 PDF 均成功完成 `extract_pdf_or_image` 全链路；扫描 PDF 经 `pypdfium2` 渲染后进入 OCR 分支。
- Windows OCR 不暴露字符级置信度，`windows_ocr` 返回 `confidence=0.0`，流水线据此保守标记 `needs_review=True` 并在前端显示黄色人工核对提示（符合 SPEC 低置信度人工提示要求）；Tesseract 环境按真实平均置信度计算。
- 针对 Windows OCR 字间插入空格的特点，`structure_evidence_text` 已做相邻汉字空格归一化后提取要素，实测可正确抽取 `日期=2026年05月01日`、`金额=人民币50000元`、`party_roles_present=[甲方]`、类别 `债权凭证`。

## 4. 可复现验收步骤

```bash
# 1) 迁移升级（PG16）
alembic upgrade head

# 2) 后端单测（含 R3-02/R3-04）
pytest tests/unit/test_evidence_ingest.py tests/unit/test_client_portal.py --no-cov -q

# 3) 前端构建
cd frontend && npm run build

# 4) 人工/API 验收路径（服务启动后）
# - 律师登录 → 案件详情 → “材料上传入卷” → 选择 PNG/PDF → 查看进度条/置信度/结构化要素/下载原件
# - 非成员账号访问 GET /api/v1/cases/{cid}/documents/{doc_id}/download → 403
# - 律师 POST /api/v1/portal/accounts/bind {"client_id": "...", "user_id": "<client角色用户ID>"}
# - 客户账号登录 → 自动跳转 /portal → 查看进度里程碑、终审文书在线查看/下载、支付记录
```

## 5. 未完成项（如实说明）

- 代码尚未发布至生产（生产仍受 R1-01 4C8G 窗口约束），故 R3-02 / R3-04 在台账中标记为“代码完成，待生产验收”，生产发布并实测生产 MinIO + Tesseract 后再标 `[x]`。
- R3-02 生产容器 OCR 为 Tesseract（`tesseract-ocr-chi-sim` 已在 Dockerfile 安装）；Windows 开发机使用 `windows_ocr` 时置信度恒保守提示复核。
