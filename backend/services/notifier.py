# -*- coding: utf-8 -*-
"""通知服务：macOS 系统通知（osascript）。

在关键事件主动推送：分析完成、财报发布提醒、证伪条件预警。
通知失败不影响主流程（静默忽略）。
"""
import subprocess

APP_TITLE = "价值投资分析台"


def notify(message, subtitle="", title=APP_TITLE):
    """发送 macOS 系统通知。"""
    # 转义双引号，防止注入
    def esc(s):
        return str(s).replace('"', '\\"').replace("'", "'")
    script = f'display notification "{esc(message)}" with title "{esc(title)}"'
    if subtitle:
        script += f' subtitle "{esc(subtitle)}"'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
    except Exception:
        pass  # 通知失败静默忽略


def notify_analysis_done(ticker, task_type, rating=None):
    """分析完成通知。"""
    task_names = {"value_investment": "价值投资分析", "financial_trend": "财报趋势分析",
                  "risk": "风险评估", "industry_handoff": "产业交接"}
    name = task_names.get(task_type, task_type)
    msg = f"{ticker} {name}完成"
    if rating:
        msg += f" · 评级 {rating}"
    notify(msg, subtitle="点击查看看板", title="✅ 分析完成")


def notify_earnings_released(ticker, name):
    """财报已发布提醒（不自动分析，CEO 拍板后手动触发）。"""
    notify(f"{name}（{ticker}）财报已发布，请决定是否发起分析",
           subtitle="财报已发布 · 待您决策", title="📊 财报提醒")


def notify_earnings_triggered(ticker, name):
    """兼容旧调用。"""
    notify_earnings_released(ticker, name)


def notify_alert(ticker, condition):
    """证伪条件预警通知。"""
    notify(f"{ticker}：{condition}", subtitle="可证伪条件接近/触发", title="⚠️ 投资预警")
