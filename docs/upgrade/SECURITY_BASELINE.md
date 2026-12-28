# 安全基线检查表（V3.0 R2-12 / SPEC SEC-04）

> 执行频率：每次生产发布前 + 每季度复核一次；证据归档 `quality/reports/security_baseline_YYYYMMDD.md`。

## 1. 主机与 SSH

- [ ] 云主机安全组仅开放 80/443/必要运维端口，数据库/Redis/MinIO 不直接暴露公网
- [ ] SSH 禁止密码登录：`PasswordAuthentication no`、`PermitRootLogin no`（或仅密钥 + 来源 IP 白名单）
- [ ] 运维账号使用密钥登录且最小权限（非日常 root；sudo 留痕）
- [ ] 系统与依赖安全更新有月度补丁窗口，容器基础镜像按季度更新
- [ ] Docker 仅监听必要端口；Docker socket 权限最小化

## 2. 密钥与配置

- [ ] `.env` 权限 600，属主非其他用户；不入 git、不进镜像层、不进日志
- [ ] `SECRET_KEY`、`FIELD_ENC_KEY`、数据库/Redis/MinIO 口令为高熵随机值且分环境隔离
- [ ] LLM / 搜索 / 支付 / 硅基流动等 API Key 按环境分离；泄露/离职即轮换
- [ ] 字段加密密钥轮换流程已演练（`ROTATING_FIELD_ENC_KEYS` + 重加密计划）
- [ ] 备份文件加密，异地存储独立凭据并限制访问（对象存储桶私有 + 生命周期/对象锁）

## 3. 应用安全配置

- [ ] `ENV=production`、`ALIPAY_SANDBOX=false`（正式支付）、调试/文档端点关闭
- [ ] CORS 仅允许生产域名；HTTPS 强制跳转并配置 HSTS 等安全头
- [ ] 管理员/律师已开启 TOTP MFA；前端仅使用 httpOnly Cookie（无 localStorage 令牌）
- [ ] 登录失败锁定、限流、防重放、CSRF 校验在生产生效
- [ ] 审计哈希链每日根锚定 cron 运行，外部 WORM/异地锚定可访问，`/audit/verify` intact
- [ ] 监控告警 Webhook 可达；告警演练（停服/高内存）最近一次通过
- [ ] 备份定时任务运行；最近一次恢复演练通过（`quality/reports/backup_drill_*.md`）
- [ ] 日志抽查无明文密码/证件号/密钥/案卷敏感正文（脱敏回归）
- [ ] 依赖漏洞扫描（`pip-audit --strict`）无高危；前端依赖审查通过

## 4. 数据与权限

- [ ] RBAC 角色-权限矩阵与人员岗位一致，离职人员账号及时停用
- [ ] 样章明确标注 `legal_effect=false`；对外文案无“具备法律效力”等表述
- [ ] 涉密案件仍禁止公域模型/公域数据源；`LLM_PRIVATE_ENABLED` 状态与决策一致
- [ ] 个保接口（导出/注销）演练通过；PIPIA 定期复评
- [ ] 第三方渗透测试/红队（或等效内测）完成且高危问题闭环

## 5. 复核记录

| 日期 | 复核人 | 结论 | 未关闭项 |
|---|---|---|---|
| 2026-12-28 | 项目技术负责人（基线编制） | 待逐项打勾 | SSH/密钥/生产演练项待上线执行 |
