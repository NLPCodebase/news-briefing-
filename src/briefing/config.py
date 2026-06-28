"""加载 .env 与 YAML 配置。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
PROMPTS_DIR = PROJECT_ROOT / "prompts"
DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"
BRIEFS_DIR = DATA_DIR / "briefs"
STATE_DIR = DATA_DIR / "state"
ARCHIVE_DIR = DATA_DIR / "archive"
AUDIT_DIR = DATA_DIR / "audit"
INFO_DIR = DATA_DIR / "info"   # 0.5.x: 信息收集 Word 输出目录

for d in (DATA_DIR, LOGS_DIR, BRIEFS_DIR, STATE_DIR, ARCHIVE_DIR, AUDIT_DIR, INFO_DIR):
    d.mkdir(parents=True, exist_ok=True)

# 加载 .env（覆盖已存在的环境变量为 .env 中的值）
load_dotenv(PROJECT_ROOT / ".env", override=False)


class MailConfig(BaseModel):
    host: str
    port: int = 465
    use_ssl: bool = True
    user: str
    password: str
    from_name: str = "七〇六所市场商机日报"


class AppConfig(BaseModel):
    anthropic_api_key: str
    anthropic_model: str = "claude-sonnet-4-6"
    use_claude_cli: bool = False
    newsapi_key: str = ""
    mail: MailConfig
    daily_run_hour: int = 8
    daily_run_minute: int = 0
    timezone: str = "Asia/Shanghai"
    brief_max_words: int = 1500
    brief_language: str = "zh-CN"


def _mail_config() -> MailConfig:
    return MailConfig(
        host=os.environ.get("MAIL_HOST", "smtp.163.com"),
        port=int(os.environ.get("MAIL_PORT", "465")),
        use_ssl=os.environ.get("MAIL_USE_SSL", "true").lower() == "true",
        user=os.environ["MAIL_USER"],
        password=os.environ["MAIL_PASS"],
        from_name=os.environ.get("MAIL_FROM_NAME", "七〇六所市场商机日报"),
    )


def get_config() -> AppConfig:
    use_cli = os.environ.get("USE_CLAUDE_CLI", "false").lower() == "true"
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not use_cli and (not api_key or "PLACEHOLDER" in api_key):
        raise RuntimeError(
            "ANTHROPIC_API_KEY 未配置或仍是占位符；请编辑 .env 填入真实 key，"
            "或将 USE_CLAUDE_CLI 设为 true 走 Claude Code CLI 通道。"
        )
    return AppConfig(
        anthropic_api_key=api_key,
        anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6"),
        use_claude_cli=use_cli,
        newsapi_key=os.environ.get("NEWSAPI_KEY", ""),
        mail=_mail_config(),
        daily_run_hour=int(os.environ.get("DAILY_RUN_HOUR", "8")),
        daily_run_minute=int(os.environ.get("DAILY_RUN_MINUTE", "0")),
        timezone=os.environ.get("TIMEZONE", "Asia/Shanghai"),
        brief_max_words=int(os.environ.get("BRIEF_MAX_WORDS", "1500")),
        brief_language=os.environ.get("BRIEF_LANGUAGE", "zh-CN"),
    )


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_sources() -> list[dict[str, Any]]:
    return load_yaml(CONFIG_DIR / "sources.yaml").get("sources", [])


def load_recipients() -> dict[str, list[str]]:
    return load_yaml(CONFIG_DIR / "recipients.yaml")


def load_user_profile() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "user_profile.yaml").get("profile", {})


def load_prompt_template() -> str:
    return (PROMPTS_DIR / "briefing.md").read_text(encoding="utf-8")
