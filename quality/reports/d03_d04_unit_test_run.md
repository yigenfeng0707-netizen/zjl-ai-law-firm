# D0-03 / D0-04 单元测试通过日志

- **代码与测试提交 SHA**：`89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf`（已推送 `origin/master`）
- **绑定 CI Run**：`52448504650`（https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52448504650 ），`lint` / `unit-test` / `security-scan` / `integration-test` / `build` / `e2e` 6 项检查全部 `success`（结论核验时间 2026-12-29）。
- **执行环境**：本机 Windows 11，Python 3.11.15，`.venv`（非生产库、无外部密钥写入报告）。
- **本地 C2 全量单测**：`pytest tests/unit -m unit --cov=backend --cov=orchestrator --cov-fail-under=70` 实测 **306 passed**，总覆盖率 **84.09%**，`ruff check` 与 `ruff format --check` 通过。

## 定向复跑命令与输出

命令：

```powershell
.venv/Scripts/python.exe -m pytest tests/unit/test_d03_d04_env_budget.py -m unit -v --no-cov
```

退出码：`0`

输出（2026-12-29 复跑）：

```text
collected 5 items

tests/unit/test_d03_d04_env_budget.py::test_env_example_covers_100_percent_settings_and_clean_endpoints PASSED [ 20%]
tests/unit/test_d03_d04_env_budget.py::test_budget_exceeded_raises_and_zero_http_calls PASSED [ 40%]
tests/unit/test_d03_d04_env_budget.py::test_budget_redis_error_fail_closed_blocks_without_http PASSED [ 60%]
tests/unit/test_d03_d04_env_budget.py::test_budget_redis_error_fail_open_allows_and_logs_warning PASSED [ 80%]
tests/unit/test_d03_d04_env_budget.py::test_secret_sensitivity_fallback_never_points_to_public_domain PASSED [100%]

============================== 5 passed in 2.72s ==============================
```

## 覆盖判据映射

- `test_env_example_covers_100_percent_settings_and_clean_endpoints`：`Settings.model_fields` 对应环境变量在 `.env.example` 100% 存在；无 `antdigital` / `minekuai` 残留；所有 `*_KEY` 均为空或占位说明（对应 D0-03 ①②③）。
- `test_budget_exceeded_raises_and_zero_http_calls`：Redis 正常且超限抛 `LLM_BUDGET_EXCEEDED`、HTTP 调用 0 次（D0-04 场景①）。
- `test_budget_redis_error_fail_closed_blocks_without_http`：Redis 异常且 `llm_budget_fail_closed=True` 时抛 `LLM_BUDGET_UNAVAILABLE`、HTTP 客户端计数 0 次（D0-04 场景②）。
- `test_budget_redis_error_fail_open_allows_and_logs_warning`：`llm_budget_fail_closed=False` 时放行并记录 warning 告警（D0-04 场景③）。
- `test_secret_sensitivity_fallback_never_points_to_public_domain`：`SECRET` 密级下兜底链不指向公域（铁律⑥既有行为回归）。
