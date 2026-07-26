# -*- coding: utf-8 -*-
"""直连 LLM API 客户端（生产可用，不依赖 codex）。

用 OpenAI 兼容接口直连阿里云百炼 Token Plan（或其他 OpenAI 兼容服务）。
生产部署时把 API key 配成环境变量即可，系统可部署到任何服务器。

配置优先级：环境变量 > .env 文件 > codex auth.json（本地开发兜底）
"""
import os
import json
from pathlib import Path
from openai import OpenAI

# 阿里云百炼 Token Plan（OpenAI 兼容）
DEFAULT_BASE_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"

# 模型分级（可按需调整）：强模型做深度分析，轻量模型做高频合成
MODELS = {
    "strong": os.getenv("LLM_MODEL_STRONG", "qwen3.8-max-preview"),  # 深度分析（强制思考，慢但深）
    "fast":   os.getenv("LLM_MODEL_FAST", "qwen3.8-max-preview"),    # 会议发言/摘要
    "extract": os.getenv("LLM_MODEL_EXTRACT", "qwen3.6-flash"),      # 结构化提取（快速，不强制深度思考）
}


def _read_env_file():
    """从项目根目录 .env 读取配置。"""
    env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    cfg = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def _read_codex_auth_key():
    """本地开发兜底：从 codex auth.json 读 key（生产环境不用这个）。"""
    auth_path = Path.home() / ".codex" / "auth.json"
    try:
        if auth_path.exists():
            d = json.loads(auth_path.read_text(encoding="utf-8"))
            return d.get("OPENAI_API_KEY")
    except Exception:
        pass
    return None


def _get_credentials():
    """获取 API key 和 base_url。优先级：环境变量 > .env > codex auth。"""
    env_file = _read_env_file()
    api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("OPENAI_API_KEY") \
        or env_file.get("DASHSCOPE_API_KEY") or env_file.get("OPENAI_API_KEY")
    base_url = os.getenv("LLM_BASE_URL") or env_file.get("LLM_BASE_URL") or DEFAULT_BASE_URL
    if not api_key:
        api_key = _read_codex_auth_key()  # 本地开发兜底
    return api_key, base_url


_client = None

def get_client():
    global _client
    if _client is None:
        api_key, base_url = _get_credentials()
        if not api_key:
            raise RuntimeError(
                "未配置 LLM API key。生产环境请设置环境变量 DASHSCOPE_API_KEY，"
                "或在项目根目录 .env 文件中配置。")
        # 深度分析需联网搜索+长文生成，单次请求可能数分钟：加长超时(20分钟)+自动重试，避免 "Connection error"
        _client = OpenAI(api_key=api_key, base_url=base_url, timeout=1200.0, max_retries=3)
    return _client


def chat(prompt, tier="fast", system=None, temperature=0.7, max_tokens=2000, web_search=False, timeout=300):
    """直连 LLM 对话。tier: 'strong'(深度) / 'fast'(高频合成)。
    web_search=True 时启用阿里云百炼联网搜索（深度分析查财报/新闻用）。
    timeout: 单次请求超时（秒），默认 5 分钟。超时或连接失败自动重试 1 次。"""
    client = get_client()
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    kwargs = dict(model=MODELS[tier], messages=messages,
                  temperature=temperature, max_tokens=max_tokens, timeout=timeout)
    if web_search:
        kwargs["extra_body"] = {"enable_search": True}   # 阿里云百炼联网搜索
    for attempt in range(2):
        try:
            resp = client.chat.completions.create(**kwargs)
            return resp.choices[0].message.content
        except Exception as e:
            if attempt == 0 and ("timeout" in str(e).lower() or "connection" in str(e).lower()):
                print(f"[LLM] 第1次失败（{str(e)[:60]}），3秒后重试…")
                import time; time.sleep(3)
                continue
            raise


def chat_json(prompt, tier="fast", system=None, temperature=0.3, web_search=False, max_tokens=4000, timeout=300, max_retries=2):
    """直连 LLM，要求返回 JSON，解析后返回 dict。解析失败自动重试。"""
    sys_msg = (system or "") + "\n\n请只输出合法 JSON，不要任何额外文字或 markdown 代码块标记。"
    last_err = None
    for attempt in range(max_retries + 1):
        text = chat(prompt, tier=tier, system=sys_msg, temperature=temperature,
                    web_search=web_search, max_tokens=max_tokens, timeout=timeout)
        # 清理可能的 markdown 代码块标记
        text = (text or "").strip()
        if text.startswith("```"):
            parts = text.split("```")
            if len(parts) >= 2:
                text = parts[1]
                if text.startswith("json"):
                    text = text[4:]
                text = text.strip()
        # 尝试提取 JSON（兼容前后有多余文字的情况）
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        start, end = text.find("{"), text.rfind("}")
        if start == -1:
            start, end = text.find("["), text.rfind("]")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        last_err = ValueError(f"JSON 解析失败（第{attempt+1}次）：{text[:100]}")
        if attempt < max_retries:
            # 重试时降低温度，追加更强的格式约束
            sys_msg = (system or "") + "\n\n【重要】你的上次输出不是合法JSON。请严格只输出JSON，不要任何解释、标题或markdown标记。"
            temperature = max(0.1, temperature - 0.1)
    raise last_err


def chat_with_tools(messages, tools, tool_executor, tier="strong", temperature=0.3,
                    max_tokens=8000, max_iterations=12, timeout=180):
    """带工具调用的 agent 循环。
    tool_executor(name, args_dict) -> str 执行工具返回结果文本。
    timeout: 每轮 LLM 调用超时（秒）。返回最终的文本回复。"""
    client = get_client()
    msgs = list(messages)
    for _ in range(max_iterations):
        resp = client.chat.completions.create(
            model=MODELS[tier], messages=msgs, tools=tools,
            temperature=temperature, max_tokens=max_tokens, timeout=timeout)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            return msg.content or ""
        # 有工具调用：执行并把结果喂回
        msgs.append(msg)
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                result = tool_executor(tc.function.name, args)
            except Exception as e:
                result = f"工具执行失败：{str(e)[:150]}"
            msgs.append({"role": "tool", "tool_call_id": tc.id,
                         "content": str(result)[:6000]})
    return msgs[-1].get("content", "") if isinstance(msgs[-1], dict) else (msgs[-1].content or "")


if __name__ == "__main__":
    # 自测
    print("测试直连 API...")
    try:
        r = chat("用一句话介绍你自己", tier="fast", max_tokens=100)
        print("  ✓ 直连成功:", r[:80])
    except Exception as e:
        print("  ✗ 失败:", str(e)[:150])
