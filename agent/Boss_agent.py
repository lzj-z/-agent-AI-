"""
Boss Agent — 主控 CEO / 项目经理

架构：层级 Agent（Hierarchical Agents）
  Boss Agent（AgentExecutor）
    ├── market_research        → Role A AgentExecutor（子 Agent）
    ├── tech_feasibility_check → Role B AgentExecutor（子 Agent）
    ├── biz_viability_check    → Role C AgentExecutor（子 Agent）
    ├── build_prototype        → Role D AgentExecutor（子 Agent）
    └── ops_and_feedback       → Role E AgentExecutor（子 Agent）

每个子 Agent 内部拥有独立的 System Prompt、AgentExecutor 和推理循环，
通过 @tool 包装后注册到 Boss 的工具列表。
Boss 调用工具时，实际触发对应子 Agent 的完整 invoke() 执行，
子 Agent 输出结果后以 JSON 字符串返回给 Boss 继续决策。
"""
import json
import re
from datetime import datetime
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage

from model.init_llm import deepseekllm
from agent.role_A_agent import market_research
from agent.role_B_agent import tech_feasibility_check
from agent.role_C_agent import biz_viability_check
from agent.role_D_agent import build_prototype
from agent.role_E_agent import ops_and_feedback

# ---------------------------------------------------------------------------
# Load Boss system prompt from prompt file
# ---------------------------------------------------------------------------
_BOSS_PROMPT_FILE = Path(__file__).parent.parent / "prompt" / "Boss_agent.md"
_BOSS_SYSTEM_PROMPT = _BOSS_PROMPT_FILE.read_text(encoding="utf-8")

# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------
TOOLS = [
    market_research,
    tech_feasibility_check,
    biz_viability_check,
    build_prototype,
    ops_and_feedback,
]

# ---------------------------------------------------------------------------
# Agent graph (LangChain 1.0 — create_agent returns a compiled LangGraph)
# ---------------------------------------------------------------------------
_graph = create_agent(
    model=deepseekllm,
    tools=TOOLS,
    system_prompt=_BOSS_SYSTEM_PROMPT,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_project_id(idea_raw: str) -> str:
    keyword = re.sub(r"[^\w一-鿿]", "", idea_raw)[:10]
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    return f"proj_{keyword}_{ts}"


def _build_input(idea_raw: str) -> str:
    """Construct the initial human message sent to the Boss agent."""
    project_id = _make_project_id(idea_raw)
    return (
        f"项目 ID：{project_id}\n\n"
        f"用户产品创意：\n{idea_raw}\n\n"
        "请按照你的执行框架，依次调用可用工具完成从市场调研到运营推广的完整产品孵化流程，"
        "并在流程结束后输出《项目执行全程记录》。"
    )


def _extract_html_from_messages(messages: list) -> str | None:
    """Scan ToolMessage entries for a build_prototype call that returned HTML."""
    for msg in reversed(messages):
        if isinstance(msg, ToolMessage) and msg.name == "build_prototype":
            try:
                data = json.loads(msg.content)
                html = data.get("html", "")
                if html and len(html) > 500:
                    return html
            except (json.JSONDecodeError, AttributeError, TypeError):
                pass
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run(idea_raw: str) -> dict:
    """
    Run the full product incubation pipeline via the Boss agent.

    Args:
        idea_raw: raw product idea string from the user

    Returns:
        dict with keys:
            - final_answer: str  — Boss's final Markdown report
            - html:         str | None — extracted HTML prototype
            - messages:     list — full message history from the graph
    """
    result = _graph.invoke(
        {"messages": [("human", _build_input(idea_raw))]},
        config={"recursion_limit": 60},
    )

    messages = result.get("messages", [])
    final_answer = ""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and not msg.tool_calls:
            final_answer = msg.content if isinstance(msg.content, str) else str(msg.content)
            break

    html = _extract_html_from_messages(messages)

    if html:
        out_path = Path(__file__).parent.parent / "output_prototype.html"
        out_path.write_text(html, encoding="utf-8")
        print(f"\n✅ HTML 原型已保存至：{out_path}")

    return {
        "final_answer": final_answer,
        "html": html,
        "messages": messages,
    }


if __name__ == "__main__":
    result = run("一款帮助独立开发者管理订阅用户和收款的 SaaS 工具")
    print("\n" + "=" * 60)
    print(result["final_answer"])
