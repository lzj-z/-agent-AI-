"""
Role B — 技术可行性质检员 Sub-Agent

使用 LangChain 1.0 的 create_agent 构建无工具子 Agent，
对外通过 @tool tech_feasibility_check 暴露给 Boss Agent 调用。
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
    Path(__file__).parent.parent / "prompt" / "role_B.md"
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
def tech_feasibility_check(
    idea_raw: str,
    market_report: str,
    extra_instruction: Optional[str] = "",
) -> str:
    """从技术架构师视角评估产品创意的技术可行性。
    对核心技术成熟度、开发周期、基础设施成本、合规风险、技术壁垒五个维度打分，
    输出加权总分和 pipeline_gate 门控字段（pass/fail），
    供 Boss Agent 决定是否进入原型开发。
    返回包含 report 和 json_summary 的 JSON 字符串。

    Args:
        idea_raw: 原始产品创意描述。
        market_report: market_research 工具输出的完整 Markdown 报告文本。
        extra_instruction: 可选。Boss Agent 的重评估指令，例如
            '请以精简版 MVP 重新评估' 或 '请参考合规顾问建议重评估'。
            留空则按默认框架评估。
    """
    user_input = (
        f"原始产品创意：\n{idea_raw}\n\n"
        f"市场调研报告（来自 market_research 子 Agent）：\n{market_report}"
    )
    if extra_instruction:
        user_input += f"\n\nBoss Agent 重评估指令：{extra_instruction}"

    result = _agent.invoke({"messages": [("human", user_input)]})
    report_text = _last_ai_text(result)
    return json.dumps(
        {"report": report_text, "json_summary": _extract_json(report_text)},
        ensure_ascii=False,
    )
