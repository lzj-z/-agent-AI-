"""
Role D — 设计师 / 开发工程师 Sub-Agent

使用 LangChain 1.0 的 create_agent 构建无工具子 Agent，
对外通过 @tool build_prototype 暴露给 Boss Agent 调用。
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
    Path(__file__).parent.parent / "prompt" / "role_D.md"
).read_text(encoding="utf-8")

_agent = create_agent(
    model=deepseekllm,
    tools=[],
    system_prompt=_SYSTEM_PROMPT,
)

_HTML_RE = re.compile(r"```html\s*(.*?)```", re.DOTALL)


def _extract_html(text: str) -> str:
    match = _HTML_RE.search(text)
    return match.group(1).strip() if match else ""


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
def build_prototype(
    idea_summary: str,
    top_user_segment: str,
    key_opportunity: str,
    recommended_business_model: str,
    mvp_estimate_weeks: int,
    estimated_monthly_cost_cny: int,
    pipeline_gate_B: str,
    pipeline_gate_C: str,
    extra_instruction: Optional[str] = "",
) -> str:
    """基于市场调研、技术评估、商业评估的综合结论，设计并输出一个可在浏览器直接打开
    的单文件 HTML 产品原型。仅在 tech_feasibility_check 和 biz_viability_check
    均返回 pipeline_gate=pass 时才应被调用。
    返回包含 report、html、aborted 字段的 JSON 字符串。

    Args:
        idea_summary: 来自 market_research 的 idea_summary 字段。
        top_user_segment: 来自 market_research 的 top_user_segment 字段。
        key_opportunity: 来自 market_research 的 key_opportunity 字段。
        recommended_business_model: 来自 biz_viability_check 的
            recommended_business_model 字段。
        mvp_estimate_weeks: 来自 tech_feasibility_check 的 mvp_estimate_weeks 字段。
        estimated_monthly_cost_cny: 来自 tech_feasibility_check 的
            estimated_monthly_cost_cny 字段。
        pipeline_gate_B: tech_feasibility_check 的 pipeline_gate，必须为 pass。
        pipeline_gate_C: biz_viability_check 的 pipeline_gate，必须为 pass。
        extra_instruction: 可选。Boss Agent 的修复或迭代指令，例如
            '请补充定价页面' 或 'UI 设计顾问建议：...'。
    """
    if pipeline_gate_B != "pass" or pipeline_gate_C != "pass":
        msg = (
            f"前置校验未通过，build_prototype 子 Agent 终止。"
            f"pipeline_gate_B={pipeline_gate_B}, pipeline_gate_C={pipeline_gate_C}"
        )
        return json.dumps({"report": msg, "html": "", "aborted": True}, ensure_ascii=False)

    context = json.dumps(
        {
            "pipeline_gate_B": pipeline_gate_B,
            "pipeline_gate_C": pipeline_gate_C,
            "idea_summary": idea_summary,
            "top_user_segment": top_user_segment,
            "key_opportunity": key_opportunity,
            "recommended_business_model": recommended_business_model,
            "mvp_estimate_weeks": mvp_estimate_weeks,
            "estimated_monthly_cost_cny": estimated_monthly_cost_cny,
        },
        ensure_ascii=False,
    )
    user_input = f"上游评估摘要（JSON）：\n{context}"
    if extra_instruction:
        user_input += f"\n\nBoss Agent 修复/迭代指令：{extra_instruction}"

    result = _agent.invoke({"messages": [("human", user_input)]})
    report_text = _last_ai_text(result)
    html = _extract_html(report_text)
    return json.dumps(
        {"report": report_text, "html": html, "aborted": False},
        ensure_ascii=False,
    )
