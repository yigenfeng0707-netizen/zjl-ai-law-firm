"""应用配置（SPEC 1.4.1：pydantic-settings，密钥只走 .env/环境变量）"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- 运行环境 ----
    env: Literal["development", "staging", "production"] = "development"
    app_name: str = "紫荆莲AI律所"
    api_prefix: str = "/api/v1"
    web_dist_dir: str = ""
    secret_key: str = Field(min_length=32)

    # ---- PostgreSQL ----
    postgres_user: str = "zjl_admin"
    postgres_password: str = ""
    postgres_db: str = "zjl_law"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # ---- Redis ----
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str = ""

    # ---- MinIO ----
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_bucket_secure: str = "zjl-secure"
    minio_use_ssl: bool = False

    # ---- JWT ----
    jwt_algorithm: str = "HS256"
    jwt_access_expire_minutes: int = 30
    jwt_refresh_expire_days: int = 7
    login_max_fail: int = 5
    login_lock_minutes: int = 15

    # ---- 字段加密 ----
    field_enc_key: str = ""  # 留空时开发环境自动生成；生产必须固定

    # ---- 模型路由层 ----
    llm_low_model: str = "u2-flash"
    llm_mid_model: str = "u2-med"
    llm_high_model: str = "u2"
    llm_api_base: str = ""
    llm_api_key: str = ""
    # 分档独立网关（留空则回落到共享 llm_api_base/llm_api_key）
    llm_low_base: str = ""
    llm_low_key: str = ""
    llm_mid_base: str = ""
    llm_mid_key: str = ""
    llm_high_base: str = ""
    llm_high_key: str = ""
    # 兜底网关（主网关失败时依次尝试；protocol: openai=OpenAI 兼容 /v1，anthropic=Anthropic 兼容 /messages）
    llm_fallback_protocol: str = "openai"
    llm_fallback_base: str = ""
    llm_fallback_key: str = ""
    llm_fallback_model: str = ""
    # 二级兜底网关（可选，一级兜底也失败时再尝试）
    llm_fallback2_protocol: str = "openai"
    llm_fallback2_base: str = ""
    llm_fallback2_key: str = ""
    llm_fallback2_model: str = ""
    llm_private_enabled: bool = False
    llm_private_base: str = "http://localhost:11434/v1"
    llm_private_model: str = "qwen2.5:14b"
    llm_embed_model: str = "BAAI/bge-m3"  # RAG 向量模型（OpenAI 兼容 /embeddings）
    llm_embed_base: str = ""  # 向量端点独立配置（留空回落 llm_api_base；本地 Ollama 零公域外流）
    llm_embed_key: str = ""
    llm_timeout_seconds: float = 60.0  # 单次 LLM 调用超时（SPEC SRE-04）
    llm_daily_token_budget: int = 2_000_000  # 全局每日 token 预算（0=不限；SPEC SEC-04）
    llm_budget_fail_closed: bool = False  # Redis 预算读取异常时是否拒绝调用（生产建议 true）

    # ---- 北大法宝 MCP（外部权威法规/案例数据源，方案见 docs/upgrade/PLAN_KB_OPS_EVAL_PKULAW.md §3）----
    pkulaw_enabled: bool = False
    pkulaw_token: str = ""
    pkulaw_gateway_base: str = "https://apim-gateway.pkulaw.com"
    pkulaw_endpoint: str = "/mcp-law-agg/mcp"
    pkulaw_timeout_seconds: float = 20.0
    pkulaw_daily_call_budget: int = 40  # 每日计费调用上限（0=不限，仅离线任务可放宽）
    pkulaw_cache_ttl_seconds: int = 604800  # 检索/取条结果缓存 7 天
    pkulaw_secret_case_block: bool = True  # 涉密案件禁止调用公域数据源（铁律⑥）

    # ---- 限流/防重放 ----
    rate_limit_per_minute: int = 120
    replay_window_seconds: int = 300

    # ---- 数字员工（AI 律师助理，仅内部受控使用）----
    digital_staff_enabled: bool = True  # 总开关；紧急停用可设 false
    digital_staff_intake_enabled: bool = True  # 接案分诊助理独立开关
    digital_staff_contract_review_enabled: bool = True  # 合同审查助理独立开关
    digital_staff_labor_enabled: bool = True  # 劳动争议专项助理独立开关

    # ---- 审计 ----
    audit_retention_days: int = 180
    audit_anchor_dir: str = "audit_anchors"  # 每日哈希链根锚定文件目录（可挂载到独立存储/WORM）
    audit_anchor_remote_dir: str = ""  # 可选：锚定文件同步到的第二目录/对象存储挂载点

    # ---- 支付宝（阶段四：留空自动 mock 模式；沙箱/生产填商户密钥）----
    alipay_app_id: str = ""
    alipay_app_private_key: str = ""  # 应用私钥 PEM
    alipay_public_key: str = ""  # 支付宝公钥 PEM（验签用）
    alipay_sandbox: bool = True
    alipay_mock_token: str = ""  # mock 回调令牌（留空自动派生）
    public_base_url: str = "http://localhost:8799"  # 对外可达基地址（notify/return 回调用，生产必须配）

    # ---- 电子签章 ----
    seal_org_name: str = "紫荆莲律师事务所"
    seal_no: str = "1101010088888"

    # ---- Celery ----
    celery_task_timeout: int = 900
    celery_max_retries: int = 3
    # task_acks_late=True 下 prefetch=1 会把并发消费者饿成串行（R4-03 实测并行因子 1.19 vs 3.87）
    celery_prefetch_multiplier: int = 8

    # ---- V3.0 R3-03 通知中心与可选邮件 ----
    notify_email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_ssl: bool = True
    notify_email_max_attempts: int = 3

    # ---- V3.0 R3-06 OTel 与结构化日志 ----
    otel_enabled: bool = True
    otel_service_name: str = "zjl-law-ai"
    otel_exporter_otlp_endpoint: str = ""  # 配置后额外导出 OTLP HTTP；默认写本地 JSONL span 文件
    otel_trace_file: str = "logs/traces/spans.jsonl"  # 留空则不落盘 span 文件（仅内存索引）
    log_file_enabled: bool = False  # 开启后写 log_dir/app.log（RotatingFileHandler 轮转）
    log_dir: str = "logs"

    # ---- V3.0 R3-07 成本预算与线上漂移阈值（0 表示关闭该项预算限制）----
    llm_daily_cost_budget_cny: float = 200.0
    llm_monthly_cost_budget_cny: float = 3000.0
    case_cost_alert_cny: float = 50.0
    drift_min_samples: int = 5
    drift_gate_fail_rate_max: float = 0.30
    drift_fallback_rate_max: float = 0.30
    drift_human_reject_rate_max: float = 0.40
    drift_llm_parse_error_rate_max: float = 0.05

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def async_database_url(self) -> str:
        return self.database_url  # psycopg v3 同步驱动；异步场景改 +asyncpg

    @property
    def redis_url(self) -> str:
        auth = f":{self.redis_password}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    def model_post_init(self, __context) -> None:  # noqa: D401
        """生产环境强制校验：禁止默认弱密钥"""
        if self.is_production:
            if self.secret_key in ("change-me", "") or len(self.secret_key) < 32:
                raise ValueError("生产环境 SECRET_KEY 必须为 32 字符以上的随机串")
            if not self.field_enc_key:
                raise ValueError("生产环境 FIELD_ENC_KEY 必须显式配置")
            if self.postgres_password in ("change-me-strong-password", ""):
                raise ValueError("生产环境 POSTGRES_PASSWORD 禁止使用模板默认值")


@lru_cache
def get_settings() -> Settings:
    return Settings()
