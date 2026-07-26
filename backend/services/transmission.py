# -*- coding: utf-8 -*-
"""产业传导推理模块（从 briefing.py 拆出）。

核心函数：
  analyze_transmissions_auto(news, industry_news) → 晨报自动传导推理
  合并事件识别+传导推理为一次 LLM 调用（速度优化：省 2-3 次调用）
"""
import json
import re
import datetime

from database.db import get_conn
from services import llm_client


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def analyze_transmissions_auto(company_news, industry_news):
    """晨报自动传导推理：新闻 → 事件+传导一步到位。

    优化：事件识别和传导推理合并为一次 LLM 调用（原来分两步，每事件一次调用）。
    返回 {"events_created": int, "transmissions_created": int, "summary": [...]}
    """
    from services.industry_tracking import (
        list_industries, get_industry_map, add_event, add_transmission, list_events
    )

    industries = list_industries()
    if not industries:
        return {"events_created": 0, "transmissions_created": 0, "summary": []}

    # 收集新闻
    news_items = []
    for n in (company_news or []):
        title = n.get("title") or n.get("headline") or n.get("event", "")
        if title:
            news_items.append(f"[{n.get('ticker','')}] {title}")
    for n in (industry_news or []):
        if isinstance(n, dict):
            title = n.get("title") or n.get("headline") or ""
            if title:
                news_items.append(f"[产业] {title}")
    if not news_items:
        return {"events_created": 0, "transmissions_created": 0, "summary": []}

    # 构建链条地图（带精确 ID 和玩家列表）
    chain_summaries = []
    chain_maps = {}
    for ind in industries:
        m = get_industry_map(ind["id"])
        chain_maps[ind["id"]] = m
        for ch in m["chains"]:
            nodes_list = ", ".join(f"{n['node_name']}(id={n['id']})" for n in ch["nodes"])
            players_list = ", ".join(
                f"{p['company_name']}({p.get('ticker','')})" for p in ch["players"] if p.get("ticker"))
            chain_summaries.append({
                "industry_id": ind["id"],
                "industry_name": ind["name"],
                "chain_id": ch["id"],
                "chain_name": ch["chain_name"],
                "nodes": [{"id": n["id"], "name": n["node_name"]} for n in ch["nodes"]],
                "nodes_list": nodes_list,
                "players_list": players_list,
                "players": [{"node": p["node_name"], "name": p["company_name"],
                             "ticker": p["ticker"], "company_id": p["company_id"]}
                            for p in ch["players"] if p.get("ticker")],
                "edges": [{"from": e["from_name"], "to": e["to_name"], "mechanism": e["mechanism"],
                           "lag": e["normal_lag"], "strength": e["strength"]} for e in ch["edges"]],
            })

    # 已有事件（防重复）
    existing_titles = []
    for ind in industries:
        for e in list_events(industry_id=ind["id"], status="active"):
            existing_titles.append(e["title"])
        for e in list_events(industry_id=ind["id"], status="monitoring"):
            existing_titles.append(e["title"])

    # 构建链条文本
    chains_text = "\n".join(
        f"- 产业ID={cs['industry_id']} 链条ID={cs['chain_id']} [{cs['industry_name']}/{cs['chain_name']}]\n"
        f"  节点(从中选): {cs['nodes_list']}\n"
        f"  玩家(传导目标从中选): {cs['players_list']}"
        for cs in chain_summaries)

    news_text = "\n".join(news_items[:20])

    # ═══ 一次 LLM 调用：同时识别事件 + 推理传导 ═══
    prompt = f"""你是产业研究分析师。从今日新闻中识别扰动事件，并沿产业链推理传导影响。一步完成。

【今日新闻】
{news_text}

【产业链条地图】
{chains_text}

【已有事件（避免重复）】
{chr(10).join(existing_titles) if existing_titles else "无"}

【任务】
1. 识别扰动事件（改变了链条上某节点的供需/价格/产能的事件）
2. 对每个事件，沿链条推理对玩家公司的传导影响

【过滤规则】
- 排除：宏观货币政策、大盘涨跌、分析师调目标价、例行行情
- 相似新闻合并为一个事件，最终事件 ≤ 3 个
- 正面和负面都要识别

【输出格式】JSON 数组，每个事件含传导：
[{{
  "title": "事件标题(10字内)",
  "industry_id": 产业ID(数字),
  "chain_id": 链条ID(数字),
  "node_id": 节点ID(数字,从节点列表选),
  "node_name": "节点名",
  "direction": "正面/负面/中性",
  "significance": "高/中/低",
  "transmissions": [
    {{
      "target_node": "受影响节点(从节点列表选)",
      "target_ticker": "公司代码(从玩家列表选)",
      "direction": "正面/负面/中性",
      "strength": "强/中/弱",
      "lag": "时滞",
      "mechanism": "机制",
      "hedge": "对冲因素",
      "action_hint": "具体行动提示"
    }}
  ]
}}]

【action_hint 范例·必须达到这个水准】
好的：
- "SK海力士HBM4送样→NVDA下一代GPU内存带宽+50%，若Q4量产确认则FY27 EPS上修空间约8-12%"
- "设备交付延期→AMAT当季营收指引下修概率超60%，耗材业务增速需>15%才能覆盖整机下滑"
坏的（禁止）：
- "逢回调布局核心算力龙头"
- "密切跟踪产能利用率及资本开支指引"

【硬性约束】
- industry_id/chain_id/node_id 必须从上面给出的ID中选
- target_ticker 必须从该链条的玩家列表中选
- 每事件传导 ≤ 3 条，只保留强/中
- 无值得追踪的事件则返回 []
只输出 JSON。"""

    try:
        results = llm_client.chat_json(prompt, tier="extract", temperature=0.2, max_tokens=4000, timeout=180)
    except Exception:
        return {"events_created": 0, "transmissions_created": 0, "summary": []}

    if not isinstance(results, list):
        results = [results] if isinstance(results, dict) else []

    # 校验 + 入库
    valid_industry_ids = {ind["id"] for ind in industries}
    valid_chain_ids = set()
    for m in chain_maps.values():
        for ch in m["chains"]:
            valid_chain_ids.add(ch["id"])

    events_created = 0
    transmissions_created = 0
    summary = []

    for evt_data in results[:3]:
        if not evt_data.get("title") or evt_data.get("significance") not in ("高", "中"):
            continue

        industry_id = evt_data.get("industry_id")
        chain_id = evt_data.get("chain_id")
        node_id = evt_data.get("node_id")

        # 校验 ID
        if industry_id not in valid_industry_ids:
            continue
        if chain_id not in valid_chain_ids:
            m = chain_maps.get(industry_id)
            if m and m["chains"]:
                chain_id = m["chains"][0]["id"]
            else:
                continue
        # 校验 node_id
        if node_id:
            m = chain_maps.get(industry_id)
            valid_nids = set()
            if m:
                for ch in m["chains"]:
                    if ch["id"] == chain_id:
                        valid_nids = {n["id"] for n in ch["nodes"]}
            if node_id not in valid_nids:
                node_id = None

        # 保存事件
        evt = add_event(
            industry_id=industry_id,
            title=evt_data["title"],
            node_id=node_id,
            description=f"晨报自动 | {evt_data.get('direction','')}",
            source="晨报自动",
            event_date=_today()
        )
        events_created += 1

        # 保存传导
        chain_tickers = set()
        cs_match = None
        for cs in chain_summaries:
            if cs["chain_id"] == chain_id:
                cs_match = cs
                chain_tickers = {p["ticker"] for p in cs["players"]}
                break

        for t in (evt_data.get("transmissions") or [])[:3]:
            ticker = t.get("target_ticker", "")
            if ticker not in chain_tickers:
                continue
            if t.get("strength") not in ("强", "中"):
                continue

            # 找 company_id 和 node_id
            target_company_id = None
            target_node_id = None
            conn = get_conn()
            if ticker:
                co = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
                if co:
                    target_company_id = co["id"]
            tn = t.get("target_node", "")
            if tn and cs_match:
                for n in cs_match["nodes"]:
                    if n["name"] == tn or tn in n["name"] or n["name"] in tn:
                        target_node_id = n["id"]
                        break
            conn.close()

            # 质量校验
            hint = t.get("action_hint", "")
            if hint and len(hint) < 30:
                cliches = ["逢回调", "密切跟踪", "逢低布局", "把握机会", "持续关注"]
                if any(cp in hint for cp in cliches):
                    hint = f"待细化：{hint}（需结合下季财报验证）"
                    t["action_hint"] = hint

            add_transmission(
                event_id=evt["id"], chain_id=chain_id,
                target_company_id=target_company_id,
                target_node_id=target_node_id,
                direction=t.get("direction", ""),
                strength=t.get("strength", ""),
                lag=t.get("lag", ""),
                mechanism=t.get("mechanism", ""),
                hedge=t.get("hedge", ""),
                action_hint=hint
            )
            transmissions_created += 1
            co_name = ticker
            if target_company_id:
                conn2 = get_conn()
                co_row = conn2.execute("SELECT name FROM companies WHERE id=?", (target_company_id,)).fetchone()
                conn2.close()
                if co_row:
                    co_name = co_row["name"]
            summary.append(f"{evt_data['title']} → {co_name} [{t.get('direction','')}/{t.get('strength','')}] {hint}")

    return {"events_created": events_created, "transmissions_created": transmissions_created, "summary": summary}
