"""端到端测试 enrich_brief (Layer 1 + Layer 2)。

用法: python scripts/test_enrich_e2e.py
"""
import asyncio
import io
import sys
from pathlib import Path

# Windows GBK 控制台兼容
if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# 让脚本能 import src.briefing
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.briefing.models import Brief, IntentTenderItem, PurchaseTenderItem
from src.briefing.enrich import enrich_brief

ITEMS = [
    ("INTENT",   "保障管理控制验证",     "8a1d031d9d897c53019ed9e5aab802c8"),
    ("INTENT",   "数据加工处理服务",     "8a1d04c59e9211fe019efc2b68b6277a"),
    ("INTENT",   "法规制度查询工具",     "8a1d04639f1bc3f2019f1cc8c96111cb"),
    ("PURCHASE", "长城云盒服务",         "8a1d03669f1bc3ef019f1cb178c60e30"),
    ("PURCHASE", "安装监控布网线",       "8a1d043e9f1bb7c8019f1c8f2bb909e4"),
    ("PURCHASE", "电磁屏蔽机房改造",     "8a1d03679f1bc3fe019f1cdd684013fa"),
    ("PURCHASE", "网络监测服务",         "8a1d04c69e921212019f179e1da0597c"),
]

PLATFORM = "军采网-采购公告"
URL_TPL = "https://www.plap.mil.cn/freecms-glht/site/juncai/ggxx/info/2026/{}.html"


def make_brief():
    intent, purchase = [], []
    for kind, name, gid in ITEMS:
        url = URL_TPL.format(gid)
        if kind == "INTENT":
            intent.append(IntentTenderItem(
                source_platform=PLATFORM,
                project_name=name,
                budget="",
                url=url,
                sector="测试板块",
            ))
        else:
            purchase.append(PurchaseTenderItem(
                source_platform=PLATFORM,
                project_name=name,
                max_price="",
                url=url,
                sector="测试板块",
            ))
    return Brief(date="2026-07-01", intent_tenders=intent, purchase_tenders=purchase)


async def main():
    brief = make_brief()
    res = await enrich_brief(brief)
    print("\n=== Final Brief ===")
    for it in brief.intent_tenders:
        print(f"  INTENT  {it.project_name:20s} budget={it.budget!r}")
    for it in brief.purchase_tenders:
        print(f"  PURCHASE {it.project_name:20s} max_price={it.max_price!r}")
    print("\n=== Stats ===", res)


if __name__ == "__main__":
    asyncio.run(main())
