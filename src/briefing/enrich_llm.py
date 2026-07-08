"""LLM 兜底: 在正则抽不到金额时, 调 Claude CLI 对 HTML 文本做语义抽取。

调用策略:
    - enrich 阶段, 正则 (enrich.py) 对每个 URL 跑一次
    - 抽到 (budget, max_price) 任一为空, 才会入队 LLM
    - LLM 4 路并发, 单页 timeout 60s, 总超时 300s
    - LLM 失败/超时 → 留空, 不阻塞主流程

成本估算:
    - 每条输入 ≈ 4-8K token (plap 公告压缩后)
    - 每条输出 ≈ 100-200 token
    - 4 路并发, 15 URL 中 2-3 走 LLM, 单次 run ≈ ¥0.1-0.2
    - 一周 ≈ ¥1

开关:
    - 环境变量 ENRICH_LLM_FALLBACK=0 → 关闭 LLM 兜底 (默认开)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable

log = logging.getLogger("briefing.enrich_llm")


# ============================================================
# 配置
# ============================================================

_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "enrich_extract.md"
# 最大 HTML 文本字符数 (避免 LLM 输入过长)。plap 公告压缩后约 2-4K 字符, 8K 留余量。
_MAX_HTML_CHARS = 8000
# 单 LLM 调用超时 (秒)
_LLM_TIMEOUT = 60.0
# 并发数 (避免打爆 Claude API 速率限制)
_LLM_CONCURRENCY = 4


def _llm_fallback_enabled() -> bool:
    """开关: ENRICH_LLM_FALLBACK=0 关闭, 默认开。"""
    val = os.environ.get("ENRICH_LLM_FALLBACK", "1").strip()
    return val not in ("0", "false", "False", "no", "NO")


# ============================================================
# 文本压缩
# ============================================================

def _compress_html(html: str) -> str:
    """把 plap HTML 压缩成纯文本片段, 给 LLM 看。

    - 去 script/style
    - 保留表格行 (一行一个 td, 单元格用 |)
    - 保留段落, 压缩连续空白
    - 超 _MAX_HTML_CHARS 截断
    """
    if not html:
        return ""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    # 去掉噪声
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    pc = soup.find("div", id="print-content") or soup

    # 把 <table> 展平成 markdown-ish 格式
    for tbl in pc.find_all("table"):
        rows = []
        for tr in tbl.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            cells = [c for c in cells if c]
            if cells:
                rows.append("|".join(cells))
        tbl.replace_with(soup.new_string("\n".join(rows)))

    text = pc.get_text("\n", strip=True)
    # 合并多余空行
    text = re.sub(r"\n{2,}", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)

    if len(text) > _MAX_HTML_CHARS:
        text = text[:_MAX_HTML_CHARS] + "\n...(截断)..."
    return text


# ============================================================
# LLM 调用
# ============================================================

def _load_prompt_template() -> str:
    if not _PROMPT_PATH.exists():
        log.warning("prompt 模板不存在: %s", _PROMPT_PATH)
        return ""
    return _PROMPT_PATH.read_text(encoding="utf-8")


def _build_user_prompt(html_text: str) -> str:
    """用 enrich_extract.md 模板 + HTML 文本拼 user prompt。

    注意: 模板里的 {html_text} 会被替换。
    """
    tpl = _load_prompt_template()
    if not tpl:
        return ""
    return tpl.replace("{html_text}", html_text)


def _call_claude_cli_sync(prompt: str) -> dict:
    """调 Claude CLI (经 stdin), 返回解析后的 dict。

    复用 processor._call_claude_cli 的写法, 但更轻: 单段 prompt 直接 -p 传。
    """
    from .config import get_config
    cfg = get_config()

    system_part, _, user_part = prompt.partition("# 规则")
    if not system_part.strip():
        system_part = "你是一名严谨的财务信息抽取专家。\n\n"
        user_part = prompt
    else:
        # 拼回去: system + "# 规则" + user
        system_part = system_part.strip() + "\n\n# 规则"
        user_part = user_part.strip()

    tmp_dir = Path(tempfile.gettempdir())
    sys_path = tmp_dir / "enrich_extract_system.md"
    user_path = tmp_dir / "enrich_extract_user.md"
    sys_path.write_text(system_part, encoding="utf-8")
    user_path.write_text(user_part, encoding="utf-8")

    cmd = [
        "claude", "-p",
        "--model", cfg.anthropic_model,
        "--system-prompt-file", str(sys_path),
        "--output-format", "text",
        "--dangerously-skip-permissions",
    ]
    log.info(
        "LLM enrich: 调用 claude CLI (system=%d 字, user=%d 字)",
        len(system_part), len(user_part),
    )
    try:
        with user_path.open("rb") as stdin_f:
            result = subprocess.run(
                cmd,
                stdin=stdin_f,
                capture_output=True,
                timeout=int(_LLM_TIMEOUT),
            )
    except subprocess.TimeoutExpired:
        log.warning("LLM enrich: claude CLI 超时 (%.0fs)", _LLM_TIMEOUT)
        return {}
    except Exception as e:  # noqa: BLE001
        log.warning("LLM enrich: claude CLI 异常: %s", type(e).__name__)
        return {}

    if result.returncode != 0:
        err = result.stderr.decode("utf-8", "ignore")[:300]
        log.warning("LLM enrich: claude CLI exit %d: %s", result.returncode, err)
        return {}
    return _parse_json_output(result.stdout.decode("utf-8", "ignore"))


def _parse_json_output(text: str) -> dict:
    """从 claude CLI 输出里抽 JSON (兼容 ```json ... ``` 围栏)。"""
    if not text:
        return {}
    # 尝试 ```json ... ``` 围栏
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # 尝试首个 {...}
    m = re.search(r"\{[^{}]*\"budget_wan\"[^{}]*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    # fallback: 整段当 JSON
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        log.warning("LLM enrich: 无法解析输出 JSON: %s", text[:200])
        return {}


# ============================================================
# 异步并发 (asyncio wrapper for subprocess)
# ============================================================

async def _llm_extract_one(html: str) -> tuple[str, str]:
    """异步调一次 LLM, 返回 (budget_str, max_price_str)。

    失败/未抽到 → 都返 ""。
    """
    text = _compress_html(html)
    if not text:
        return "", ""

    prompt = _build_user_prompt(text)
    if not prompt:
        return "", ""

    # subprocess.run 阻塞, 用 to_thread 投到默认 executor
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, _call_claude_cli_sync, prompt)
    if not data:
        return "", ""

    budget = _normalize_wan(data.get("budget_wan"))
    max_price = _normalize_wan(data.get("max_price_wan"))
    return budget, max_price


def _normalize_wan(v) -> str:
    """把 LLM 输出的 None/数字 规范成 '¥XX.XX万' / ''。"""
    if v is None:
        return ""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    if x <= 0 or x > 100_000:
        return ""
    return f"¥{x:.2f}万"


async def llm_extract_batch(
    htmls: list[tuple[str, str]],  # list of (url, html)
    concurrency: int = _LLM_CONCURRENCY,
) -> dict[str, tuple[str, str]]:
    """并发跑一批 (url, html), 返回 {url: (budget, max_price)}。

    只在正则抽不到时才调这里。
    """
    if not htmls or not _llm_fallback_enabled():
        return {}

    sem = asyncio.Semaphore(concurrency)
    results: dict[str, tuple[str, str]] = {}

    async def _one(url: str, html: str):
        async with sem:
            return url, await _llm_extract_one(html)

    tasks = [_one(u, h) for u, h in htmls]
    for fut in asyncio.as_completed(tasks):
        url, pair = await fut
        results[url] = pair
    return results


__all__ = ["llm_extract_batch", "_llm_fallback_enabled", "_compress_html"]
