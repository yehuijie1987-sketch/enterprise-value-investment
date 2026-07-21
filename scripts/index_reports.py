# -*- coding: utf-8 -*-
"""扫描 ~/Downloads/01 价值投资/ 的报告，建立索引到 reports 表。

报告分类：
  value_investment  价值投资深度分析（V3.0）
  financial_trend   财报趋势深度解读（V3.1）
  industry          产业追踪
  technical         技术面分析
  earnings_source   原始财报/Presentation/业绩公告（PDF 源材料）
  other             其他
公司匹配：用 companies 表的 中文名/英文名/ticker 在路径里匹配。
"""
import sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn

REPORT_ROOT = Path.home() / "Downloads" / "01 价值投资"

# 文件名常见变体 → 规范中文名
NAME_VARIANTS = {
    "快手科技": "快手", "小米集团": "小米", "小鹏汽车": "小鹏汽车",
    "国际商业机器": "IBM", "台积电": "台积电", "阿斯麦": "阿斯麦",
    "英伟达": "英伟达", "哔哩哔哩": "哔哩哔哩", "小马智行": "小马智行",
    "文远知行": "文远知行", "中芯国际": "中芯国际", "火箭实验室": "RKLB",
    "Google": "谷歌", "Nvidia": "英伟达", "NVDA": "英伟达", "Intel": "英特尔",
    "Microsoft": "微软", "Micsoft": "微软", "Apple": "苹果", "Amazon": "亚马逊",
    "Alphabet": "谷歌", "Broadcom": "博通", "Micron": "美光",
}

TYPE_RULES = [
    ("价值投资", "value_investment"),
    ("价值分析", "value_investment"),
    ("财报趋势", "financial_trend"),
    ("财报深度", "financial_trend"),
    ("产业追踪", "industry"),
    ("产业", "industry"),
    ("技术面", "technical"),
    ("财报", "earnings_source"),
    ("Presentation", "earnings_source"),
    ("Results", "earnings_source"),
    ("Announces", "earnings_source"),
    ("6-K", "earnings_source"),
    (" IR ", "earnings_source"),
]


def classify(name):
    low = name.lower()
    for kw, t in TYPE_RULES:
        if kw.lower() in low:
            return t
    return "other"


def extract_period(name):
    """尽力从文件名提取期间标签。"""
    m = re.search(r"FY\s*(\d{2})\s*[- ]?\s*Q([1-4])", name)
    if m:
        return f"20{m.group(1)}Q{m.group(2)}"
    m = re.search(r"(\d{4})\s*年\s*Q([1-4])", name)
    if m:
        return f"{m.group(1)}Q{m.group(2)}"
    m = re.search(r"Q([1-4])\s*(\d{4})", name)
    if m:
        return f"{m.group(2)}Q{m.group(1)}"
    m = re.search(r"(\d{4})\s*年\s*(全年|全年财报)", name)
    if m:
        return f"{m.group(1)}FY"
    return None


def main():
    conn = get_conn()
    # 构建别名 → company_id 映射
    companies = conn.execute("SELECT id,name,name_en,ticker FROM companies").fetchall()
    alias_map = {}
    for c in companies:
        for a in {c["name"], c["name_en"], c["ticker"],
                  c["ticker"].split(".")[0], NAME_VARIANTS.get(c["name"], "")}:
            if a:
                alias_map[a] = (c["id"], c["name"])
    # 按别名长度降序，优先匹配更具体的
    aliases_sorted = sorted(alias_map.keys(), key=len, reverse=True)

    files = [f for f in REPORT_ROOT.rglob("*")
             if f.is_file() and f.suffix.lower() in (".docx", ".pdf", ".html")
             and not f.name.startswith("~$")]

    inserted = 0
    unmatched = []
    type_count = {}
    conn.execute("DELETE FROM reports")   # 重建索引（幂等）
    for f in files:
        rel = str(f.relative_to(REPORT_ROOT))
        name = f.stem
        rtype = classify(name)
        period = extract_period(name + " " + rel)
        # 匹配公司
        company_id = None
        name_low, rel_low = name.lower(), rel.lower()
        for a in aliases_sorted:
            if a and (a.lower() in name_low or a.lower() in rel_low):
                company_id = alias_map[a][0]
                break
        if company_id is None:
            unmatched.append(rel)
        conn.execute("""INSERT INTO reports
            (company_id, report_type, title, file_path, period)
            VALUES (?,?,?,?,?)""",
            (company_id, rtype, name, str(f), period))
        inserted += 1
        type_count[rtype] = type_count.get(rtype, 0) + 1
    conn.commit()

    print(f"=== 报告索引完成：{inserted} 份 ===\n")
    print("按类型:")
    for t, n in sorted(type_count.items(), key=lambda x: -x[1]):
        print(f"  {t:<20}{n}")
    matched = inserted - len(unmatched)
    print(f"\n关联到公司：{matched} 份   未关联：{len(unmatched)} 份")
    if unmatched:
        print("\n未关联文件（公司可能不在追踪列表）:")
        for u in unmatched[:15]:
            print(f"  {u}")
    conn.close()


if __name__ == "__main__":
    main()
