"""
Role A — 市场调研专家 Sub-Agent

使用 LangChain 1.0 的 create_agent 构建无工具子 Agent，
对外通过 @tool market_research 暴露给 Boss Agent 调用。
"""
import json
import re
from pathlib import Path
from typing import Optional

from langchain.agents import create_agent
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from model.init_llm import deepseekllm

# --------------------------------------------------------------------------
# Sub-agent
# --------------------------------------------------------------------------
_SYSTEM_PROMPT = (
    Path(__file__).parent.parent / "prompt" / "role_A.md"
).read_text(encoding="utf-8")

# create_agent 的 system_prompt 直接转为 SystemMessage，不做模板插值，
# prompt 文件里的 JSON 示例 `{...}` 不会被当作变量解析。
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
def market_research(idea_raw: str, focus_instruction: Optional[str] = "") -> str:
    """对一个产品创意进行虚拟市场调研，输出结构化市场调研报告。
    涵盖市场规模（TAM/SAM/SOM）、目标用户画像、竞品分析矩阵、市场机会与风险，
    以及是否推荐进入该市场的最终结论。
    返回包含 report 和 json_summary 的 JSON 字符串。

    Args:
        idea_raw: 用户原始产品创意描述。
        focus_instruction: 可选。Boss Agent 的补充聚焦指令，例如
            '请聚焦付费场景验证' 或 '请聚焦最高分细分市场重做调研'。
            留空则执行全面调研。
    """
    user_input = f"产品创意：\n{idea_raw}"
    if focus_instruction:
        user_input += f"\n\n补充聚焦指令：{focus_instruction}"

    result = _agent.invoke({"messages": [("human", user_input)]})
    report_text = _last_ai_text(result)
    return json.dumps(
        {"report": report_text, "json_summary": _extract_json(report_text)},
        ensure_ascii=False,
    )
