"""
Role E — 运营总监 Sub-Agent

使用 LangChain 1.0 的 create_agent 构建无工具子 Agent，
对外通过 @tool ops_and_feedback 暴露给 Boss Agent 调用。
"""
import json
import re
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from model.init_llm import deepseekllm

# --------------------------------------------------------------------------
# Sub-agent
# --------------------------------------------------------------------------
_SYSTEM_PROMPT = (
    Path(__file__).parent.parent / "prompt" / "role_E.md"
).read_text(encoding="utf-8")

_agent = create_agent(
    model=deepseekllm,
    tools=[],
    system_prompt=_SYSTEM_PROMPT,
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _extract_json(text: str) -> dict:
    for block in reversed(re.findall(r"```json\s*(.*?)```", text, re.DOTALL)):
        try:
            return json.loads(block.strip())
        except json.JSONDecodeError:
            continue
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return {}


def _last_ai_text(result: dict) -> str:
    for msg in reversed(result.get("messages", [])):
        if isinstance(msg, AIMessage):
            content = msg.content
            return content if isinstance(content, str) else str(content)
    return ""


# --------------------------------------------------------------------------
# Tool wrapper — 供 Boss Agent 调用的接口
# --------------------------------------------------------------------------
@tool
def ops_and_feedback(
    idea_summary: str,
    top_user_segment: str,
    recommended_business_model: str,
    prototype_description: str,
) -> str:
    """模拟产品上线后的运营推广和早期用户反馈收集。
    输出冷启动策略、推广渠道矩阵、转化漏斗设计，
    以及三类模拟用户的真实反馈和 30 天数据摘要。
    返回包含 report 和 json_summary 的 JSON 字符串。

    Args:
        idea_summary: 来自 market_research 的 idea_summary 字段。
        top_user_segment: 来自 market_research 的 top_user_segment 字段。
        recommended_business_model: 来自 biz_viability_check 的
            recommended_business_model 字段。
        prototype_description: 从 build_prototype 输出的 HTML 文件注释头部
            提取的设计说明文本（页面清单、MVP 范围等）。
    """
    payload = json.dumps(
        {
            "idea_summary": idea_summary,
            "top_user_segment": top_user_segment,
            "recommended_business_model": recommended_business_model,
            "prototype_description": prototype_description,
        },
        ensure_ascii=False,
    )
    user_input = f"产品上下文：\n{payload}"

    result = _agent.invoke({"messages": [("human", user_input)]})
    report_text = _last_ai_text(result)
    return json.dumps(
        {"report": report_text, "json_summary": _extract_json(report_text)},
        ensure_ascii=False,
    )
