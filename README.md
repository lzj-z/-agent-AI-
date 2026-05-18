# AI Worker — 多 Agent 产品孵化工作流

一个把"产品创意 → 市场调研 → 技术评估 → 商业评估 → HTML 原型 → 运营反馈"整条链路交给 LLM Agent 完成的多角色工作流系统。前端是单页 Web 控制台，后端用 FastAPI + 显式状态机驱动 5 个角色 Agent 串联工作，每个环节可暂停、改输入、重跑，全程可观测。

---

## 一、项目架构

### 1.1 模块结构

```
AI_worker/
├── agent/                       # 6 个 Agent 实现（基于 LangChain 1.0 create_agent）
│   ├── Boss_agent.py            #  - Boss Agent（保留）：可工具调用的总协调
│   ├── role_A_agent.py          #  - A 市场调研专家
│   ├── role_B_agent.py          #  - B 技术可行性质检员
│   ├── role_C_agent.py          #  - C 商业可行性质检员
│   ├── role_D_agent.py          #  - D 设计师 / 开发工程师（产出 HTML 原型）
│   └── role_E_agent.py          #  - E 运营总监
│
├── prompt/                      # 6 份角色 System Prompt（Markdown 格式）
│   ├── Boss_agent.md
│   └── role_A.md ... role_E.md
│
├── model/
│   ├── init_llm.py              # DeepSeek / 通义千问 LLM 初始化
│   ├── loadenv_utils.py         # .env 加载
│   └── .env                     # API Key 配置（不入库，见下文）
│
├── backend/                     # FastAPI 服务
│   ├── server.py                # REST + SSE 端点 + 静态 UI
│   ├── pipeline.py              # 显式 Pipeline 状态机（核心）
│   ├── store.py                 # 项目状态 JSON 文件持久化
│   ├── data/                    # 运行时生成：项目 JSON + HTML 原型
│   └── static/index.html        # 单页 Web 控制台
└── README.md
```

### 1.2 工作流架构图

```
                         ┌─────────────────────────────────────┐
                         │      Web UI (backend/static)        │
                         │   项目列表  │  流水线时间线  │  角色对话  │
                         └────────┬────────────┬───────────────┘
                                  │ HTTP/SSE   │
                                  ▼            ▼
                  ┌──────────────────────────────────────────┐
                  │         FastAPI (backend/server.py)        │
                  │  /api/projects  /stream  /pause  /rerun ... │
                  └────────┬─────────────────────────┬────────┘
                           │                         │
            广播事件        │                         │ 调度
                           ▼                         ▼
              ┌──────────────────────┐   ┌──────────────────────────┐
              │  store.py            │   │  pipeline.py (状态机)      │
              │  JSON 持久化          │◀──│  Worker per project       │
              │  events / chats /    │   │  pause / resume / rerun   │
              │  stages / final     │   │  thread + asyncio queue    │
              └──────────────────────┘   └──────────────┬────────────┘
                                                        │ invoke
                            ┌───────────────────────────┴─────────────┐
                            ▼                                         │
              ┌──────────────────────────┐                            │
              │  Boss Agent              │                            │
              │  (create_agent + tools)  │   ── 可选：让 LLM 自主调度    │
              └──────────────────────────┘                            │
                                                                      │ 当前默认：状态机直调
              ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐
              │  A 市场  │  │  B 技术  │  │  C 商业  │  │  D 原型  │  │  E 运营  │
              │ Sub-Agent │ │ Sub-Agent │ │ Sub-Agent │ │ Sub-Agent │ │ Sub-Agent │
              └─────────┘  └─────────┘  └─────────┘  └─────────┘  └─────────┘
                  ▲             ▲             ▲             ▲             ▲
                  │             │             │             │             │
                ────────────  market_report   ───────────  m+b+c        m+c+d
                            (上游产物级联)

         流程门控：D 仅在 B、C 的 pipeline_gate 均为 pass 时才启动；
                   否则状态机切换到 awaiting_human，等待人工介入。
```

### 1.3 双轨调度

系统同时保留两种调度方式：

| 模式 | 触发 | 特点 |
|---|---|---|
| **状态机调度（默认）** | Web UI 创建项目 | 显式 A→B→C→D→E，可暂停/改输入/重跑，全程可观测 |
| **Boss Agent 自主调度** | `python -m agent.Boss_agent` | LLM 自主决定何时调哪个工具，过程黑盒，适合一键跑通 |

Boss Agent 的层级 Agent 设计（每个子 Agent 通过 `@tool` 暴露给 Boss）保留作为对照。

### 1.4 持久化结构

每个项目对应 `backend/data/<project_id>.json`：

```json
{
  "id": "proj_xxx_20260518xxxxxx",
  "idea": "做一个帮大学生自动排课并推荐自习室的APP",
  "status": "running | paused | done | failed | awaiting_human",
  "stages": {
    "market_research":        {"status":"succeeded","input":{...},"output":{...},"duration_ms":62318,"attempt":1, ...},
    "tech_feasibility_check": {...},
    "biz_viability_check":    {...},
    "build_prototype":        {...},
    "ops_and_feedback":       {...}
  },
  "events":  [{"ts":"...","type":"stage_started","payload":{...}}, ...],
  "chats":   {"market_research":[{"sender":"user","content":"..."}, ...]},
  "html_path": "<project_id>.html"
}
```

每次状态转移都会追加事件并通过 SSE 广播给前端，所以一个项目从开始到结束的全程都可以从这一份 JSON 完整回放。

---

## 二、角色 Prompt 设计说明

每个角色都是一份独立的 Markdown System Prompt，存放在 [prompt/](prompt/) 目录。设计共性：**人格 + 评分维度 + 输出契约（JSON Schema）+ 门控字段**。

### 2.1 Boss Agent — [prompt/Boss_agent.md](prompt/Boss_agent.md)

- 角色：CEO / 项目经理
- 职责：按执行框架依次调用 5 个子 Agent，读取每个子 Agent 返回的 JSON，根据 `pipeline_gate` 字段决定是否进入下一环节
- 输出：《项目执行全程记录》Markdown 报告
- 关键字段：`handoff_to`（调度下一节点）

### 2.2 A 市场调研专家 — [prompt/role_A.md](prompt/role_A.md)

- 人格：理性的市场分析师
- 评分维度：市场规模（TAM/SAM/SOM）、目标用户画像、竞品分析、市场机会、风险
- 输出契约：
  ```json
  {
    "idea_summary": "一句话价值主张",
    "top_user_segment": "最高价值用户群",
    "key_opportunity": "最核心机会点",
    "market_score": 7,
    "recommendation": "推荐进入 / 谨慎推荐 / 不推荐",
    "handoff_to": ["role_B", "role_C"]
  }
  ```

### 2.3 B 技术可行性质检员 — [prompt/role_B.md](prompt/role_B.md)

- 人格：保守的技术架构师，"先看能不能做出来再谈"
- 评分维度：核心技术成熟度、开发周期、基础设施成本、合规风险、技术壁垒（加权打分）
- **门控字段**：`pipeline_gate`（pass/fail），由 Boss/状态机直接读取
- 输出还包含：`mvp_estimate_weeks`、`estimated_monthly_cost_cny`、`blocking_issues`、`conditions`（不通过时的整改建议）

### 2.4 C 商业可行性质检员 — [prompt/role_C.md](prompt/role_C.md)

- 人格："没有商业模式的产品是慈善，不是生意"
- 评分维度：付费意愿、商业模式清晰度、获客成本、变现时间窗口、竞争格局
- **门控字段**：`pipeline_gate`
- 关键产物：`recommended_business_model` —— 喂给 D
- 与 B 并行执行，互相独立

### 2.5 D 设计师 / 开发工程师 — [prompt/role_D.md](prompt/role_D.md)

- 人格：执行力极强的全栈工程师
- 输入：A、B、C 的浓缩字段（`idea_summary`、`top_user_segment`、`recommended_business_model` 等）
- 输出：可在浏览器直接打开的**单文件 HTML 原型**（含课程表/地图/推荐界面等业务模块）
- 前置硬约束：`pipeline_gate_B == "pass"` 且 `pipeline_gate_C == "pass"`，否则直接 abort

### 2.6 E 运营总监 — [prompt/role_E.md](prompt/role_E.md)

- 人格：增长黑客
- 产物：冷启动策略、推广渠道矩阵、转化漏斗、3 类模拟用户反馈、30 天数据摘要

### 2.7 Prompt 设计共同原则

| 原则 | 体现 |
|---|---|
| **结构化输出契约** | 每个 Prompt 末尾都明确给出 JSON Schema，并要求"严格按格式输出，不允许多余字段" |
| **门控字段单独提取** | B、C 的 `pipeline_gate` 用单独字段而非依赖 verdict 字符串解析，便于程序判断 |
| **机器可读 + 人类可读双通道** | 同时给出 Markdown 报告（给人看）和 ```json 块（给程序解析） |
| **失败路径明示** | 不通过时强制要求给出 `conditions`（整改建议），让流程能闭环 |
| **角色人格化** | 给每个角色明确性格（保守 / 务实 / 增长黑客），降低 LLM 输出"四平八稳"的概率 |

---

## 三、API Key 配置

### 3.1 必需的 API

| 服务 | 用途 | 申请入口 |
|---|---|---|
| **DeepSeek** | 主力 LLM（`deepseek-v4-pro`） | https://platform.deepseek.com/ |
| 阿里云 DashScope | 备用 LLM + Embedding | https://dashscope.aliyun.com/ |
| Unsplash（可选） | D 生成的 HTML 原型可拉真实图片 | https://unsplash.com/developers |
| 高德地图（可选） | 自习室地图等 LBS 类原型 | https://lbs.amap.com/ |

> 当前默认实现只用 DeepSeek，其他几个 Key 在 [model/init_llm.py](model/init_llm.py) 和 [model/loadenv_utils.py](model/loadenv_utils.py) 中预留校验，缺失时会在校验阶段报错——若不需要，可注释 `loadenv_utils.py` 中对应的 `raise ValueError`。

### 3.2 配置步骤

在 `model/.env` 中填入凭据（**该文件已被项目排除入库，请勿提交**）：

```
DEEPSEEK_APIKEY=<your-deepseek-key>
DEEPSEEK_BASEURL=https://api.deepseek.com

DASHSCOPE_APIKEY=<your-dashscope-key>
DASHSCOPE_BASEURL=https://dashscope.aliyuncs.com/compatible-mode/v1

Unsplash_Access_Key=<your-unsplash-key>
GAODE_APIKEY=<your-amap-key>
```

验证配置正确：

```bash
python -m model.init_llm
# 应输出："DeepSeek LLM: ChatDeepSeekThinking..."、"Unsplash Access Key: OK" 等
```

> ⚠️ **安全提示**：如果你的 API Key 不慎在截图、聊天、Git commit 中泄露，请**立刻**到对应控制台轮换并撤销旧 Key —— LLM 服务商通常按 Token 计费，泄露后会被脚本批量调用刷账单。

---

## 四、AI 使用说明

### 4.1 用了哪些 AI 工具

| 工具 | 角色 |
|---|---|
| **Claude Code (Opus 4.7, 1M context)** | 整个工程的协同开发助手 —— 架构推演、代码生成、调试、Prompt 调优 |
| **DeepSeek (deepseek-v4-pro)** | 运行时驱动 6 个 Agent 的 LLM |
| **LangChain 1.0 / `create_agent`** | Agent 编排框架（替代旧版 `AgentExecutor`） |
| **LangGraph (内置于 LangChain 1.0)** | 由 `create_agent` 隐式编译为 `CompiledStateGraph` |

### 4.2 AI 参与的环节

| 环节 | AI 是否参与 | 具体形式 |
|---|---|---|
| **架构设计** | ✅ 高度参与 | 与 Claude 讨论"Boss 自主调度 vs 显式状态机"两种方案的取舍，最终选择显式状态机以满足"任意环节暂停/改输入/重跑"的需求 |
| **代码生成** | ✅ 高度参与 | `backend/store.py`、`backend/pipeline.py`、`backend/server.py`、`backend/static/index.html` 均由 Claude 一次性生成框架，开发者人工审阅、修正 |
| **Prompt 编写** | ✅ 部分参与 | 6 份角色 Prompt 由开发者起草人格 + 评分维度 + 输出契约骨架，Claude 协助补充 JSON Schema 描述、门控字段命名规范 |
| **Prompt 调优** | ✅ 持续 | 在迭代中遇到 LLM 输出不稳定时（如未输出 `pipeline_gate`、JSON 块嵌入注释），由 Claude 提出加约束的修复 |
| **调试** | ✅ 高度参与 | LangChain 0.x → 1.0 的 API 迁移（`AgentExecutor` 删除）、`ChatPromptTemplate` 把 prompt 中的 `{...}` 当作变量解析的隐式 bug、JSON 解析失败的友好提示 |
| **UI 设计** | ✅ 高度参与 | 三栏布局、SSE 实时刷新、阶段进度条、角色对话 typing 指示器，均由 Claude 实现 |
| **测试** | ⚠️ 仅冒烟测试 | 由于 Agent 输出的不确定性，主要靠开发者跑端到端验证；Claude 用 `TestClient` 验证了 HTTP 路径 |

### 4.3 关键 Prompt 示例

**示例 1：让 Claude 把"自主调度"改造为"显式状态机"**

> 当前 Boss Agent 用 LangChain `AgentExecutor` 自主调度——这与"任意环节暂停/改输入/重跑"的需求冲突（AgentExecutor 的工具调用循环是黑盒，无法在阶段边界暂停）。请把它改造为显式 Pipeline 状态机：
> 1. 用 Python 显式按 A→B→C→D→E 顺序串联子 Agent；
> 2. 每阶段记录 status / input / output / error / started_at / ended_at / duration_ms / attempt；
> 3. Worker 用线程跑，提供 pause / resume / cancel / restart_from_stage 接口；
> 4. D 阶段读取 B、C 的 `pipeline_gate`，未通过自动进入 awaiting_human 状态。

**示例 2：让 Claude 修复 LangChain 1.0 兼容性**

> 报错：`ImportError: cannot import name 'AgentExecutor' from 'langchain.agents'`。这是 LangChain 1.0 的破坏性改动（`AgentExecutor` 和 `create_tool_calling_agent` 被移除，统一改用 `create_agent`，返回 `CompiledStateGraph`）。请在最小改动下迁移 [agent/Boss_agent.py](agent/Boss_agent.py)，同时调整 `run()` 函数适配新的 `messages-in/messages-out` 输入输出契约。

**示例 3：B 角色 Prompt 中的输出契约约束**

```markdown
## 强约束（违反则视为失败）
- `pipeline_gate` 必须是 "pass" 或 "fail" 之一，不允许出现 "pending"、"未知"、空字符串
- `pipeline_gate` 与 `verdict` 必须一致：通过→pass，不通过→fail
- 若 fail，必须输出 `conditions` 字段说明整改建议，让 Boss 可据此重新评估
- JSON 必须放在 ```json ... ``` 代码块中，方便程序提取
```

### 4.4 如何判断 AI 输出可靠 + 做了哪些修正

| 类型 | 现象 | 修正手段 |
|---|---|---|
| **Schema 偏离** | DeepSeek 偶尔输出 `pipeline_gate: "通过"` 而非 `"pass"` | Prompt 中显式列举枚举值 + 在 Python 侧 `_extract_json` 对值做归一化 |
| **JSON 块缺失** | LLM 直接输出 Markdown 不带 ```json 块 | 正则双兜底：先找 ```json``` 再 fallback 找 `{...}` 大段（[role_A_agent.py](agent/role_A_agent.py) `_extract_json`） |
| **门控字段不一致** | `verdict="不通过"` 但 `pipeline_gate="pass"` | Prompt 中加"两个字段必须一致"的硬约束；状态机以 `pipeline_gate` 为准（数值判断永远比字符串可靠） |
| **D 阶段 HTML 截断** | LLM 输出长 HTML 时偶尔被截断 | `output["html"]` 长度 < 200 字符时不视为成功原型，状态机仍标记 succeeded 但不写文件并发出告警事件 |
| **模板变量误解析** | `ChatPromptTemplate.from_messages([("system", _SYSTEM_PROMPT)])` 把 prompt 文件里的 JSON 示例 `{...}` 当成变量插值 | 改用 `SystemMessage(content=...)` 字面量；后来又统一迁到 `create_agent(system_prompt=...)` 彻底绕开模板插值 |
| **Agent 输出过于"四平八稳"** | 早期 Prompt 让 LLM 给出"中性建议"，B 几乎不会 fail | 在 Prompt 里加入"风格保守""保守的 5 维加权评分"等人格化约束，强制要求评分 ≥ 阈值才 pass |
| **开发期幻觉** | Claude 偶尔引用不存在的 LangChain API | 用 `python -c "help(create_agent)"` 现场验证签名；Claude Code 自带 `Bash` 工具配合验证 |

### 4.5 不可绕过的人工环节

虽然 AI 参与度高，但以下环节**必须开发者亲自把关**，因为代价不对称（错了影响所有项目）：

1. **API Key 管理**：永远不要让 AI"帮你存储"凭据，凭据只能在本地 `.env` 中。
2. **Schema 决策**：哪些字段算门控（`pipeline_gate`）、哪些字段是数据（`market_score`），由人决定，AI 实现。
3. **Prompt 中的人格定调**：保守 / 务实 / 增长黑客这种取向 AI 不能替你定，因为它本身没有偏好。
4. **生产环境部署**：当前实现以 JSON 文件持久化，单机内存调度——只适合本地原型/演示，不能直接上生产。

---

## 五、启动与运行

### 5.1 环境准备

```bash
# 1. Python 3.10+ 环境
# 2. 安装依赖
pip install fastapi uvicorn langchain langchain-deepseek langchain-community pydantic
pip install dashscope requests

# 3. 配置 API Key（见上文 §3.2）
```

### 5.2 启动服务

在项目根目录 `d:/AI_worker/` 下执行：

```bash
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8000
```

启动后访问：**http://127.0.0.1:8000/**

### 5.3 输入测试用例

打开 Web UI 后：

1. 在左栏文本框输入产品创意，例如：
   ```
   做一个帮大学生自动排课并推荐自习室的APP
   ```
2. 点击【启动新流程】。
3. 中间栏出现新项目卡片，5 个阶段依次变蓝（running，带进度条 + 实时计时器）→ 绿（succeeded）。
4. 每个阶段卡片可点击展开，看到关键字段摘要；【查看完整输出】里是原始 Markdown 报告。
5. D 阶段成功后，点【查看原型】在新标签页打开生成的 HTML。
6. 右栏可切换到任意角色和它单独对话。

### 5.4 用例期望行为对照

| 输出 | 关键字段 |
|---|---|
| **A 市场调研** | 目标用户画像 = "大学生 / 重点院校 / 18-22 岁"，竞品分析包含 Notion / 课程格子 / 校园灵机等，市场规模估算 + 风险点 |
| **B 技术评估** | 例："需要对接学校教务系统，部分学校无开放 API，技术可行但需人工录入兜底方案" → `pipeline_gate=pass` |
| **C 商业评估** | 例："大学生付费意愿低，可考虑 B 端向学校收费或广告变现" → `pipeline_gate=pass`，`recommended_business_model="B 端订阅 + C 端增值"` |
| **D HTML 原型** | 单文件 HTML，包含课程表、自习室地图/列表、推荐算法模拟界面 |
| **E 运营模拟** | 冷启动渠道（小红书 / 校园论坛）+ 预计 CAC + 模拟用户反馈 |

### 5.5 人工介入：根据建议执行重跑

> 这是本系统最重要的一项能力——**门控不通过时人工调整后无缝续跑**。

下面以 B 阶段不通过为例（C 同理）：

#### 场景示例

B 给出 `pipeline_gate=fail`，并在 `conditions` 字段中提示：

> "建议将 MVP 范围收缩为：单一方言区域（如川渝）+ 单一运力平台 + 明确 B 端付费试点合同，将开发周期压缩至 10 周以内，方可重新评估通过"

此时项目状态自动变为 `awaiting_human`，流水线在 D 阶段前停下。

#### 操作步骤

1. **复制 B 的 conditions**：展开 B 卡片【查看完整输出】，把 `conditions` 那段文字复制出来。

2. **修改 B 的输入**：点 B 卡片底部【修改输入】，弹窗里会显示当前的 JSON 输入。在最后一个字段后**加逗号 + 新字段**：

   ```json
   {
     "idea_raw": "原创意保留不动",
     "market_report": "原市场报告保留不动",
     "extra_instruction": "请按以下条件重新评估技术可行性：将 MVP 范围收缩为单一方言区域（如川渝）+ 单一运力平台 + 明确 B 端付费试点合同，开发周期压缩至 10 周以内。"
   }
   ```

   > ⚠️ **常见错误**：`market_report` 字段值结尾忘了加 `,`，会报 `Expected ',' or '}'`。检查口诀：每个字段末尾加 `,`，**最后一个字段不加** `,`。

3. **点【保存并标记为待重跑】**：弹窗关闭即成功。

4. **点 B 卡片底部【从此阶段重跑】**：弹出确认框点确定。

   状态机会自动：
   - 取消当前等待中的 worker 线程
   - 把 B、C、D、E 全部重置为 pending
   - 启动新 worker 从 B 开始执行（B 会带上你的 `extra_instruction` 提示）
   - B 通过后自动继续 C → D → E

5. **观察右下事件日志**：会依次出现 `rerun_requested → stage_started(tech_feasibility_check) → stage_succeeded → ... → done`。

#### 备选：先和 B 对话核实

如果不确定整改方向是否能通过，先在右栏切换到【B 技术】tab，问一句：

> "如果按 conditions 把 MVP 收缩到 10 周以内，weighted_score 大概能到多少？哪些 blocking_issues 还会存在？"

不会触发流水线状态变化，纯粹是和该角色私聊。

#### 高级：跳过暂停直接重跑

也可以不先暂停，**任何时候**对任何阶段点【从此阶段重跑】，状态机都会自动 cancel 当前 worker 并从你指定的阶段重启。下游阶段会全部重置。

---

## 六、已知边界与改进方向

| 边界 | 当前实现 | 可能改进 |
|---|---|---|
| 暂停粒度 | 仅在阶段边界生效，单阶段内的 LLM 调用无法打断 | 改用 LCEL `astream_events` + 协程取消 |
| 持久化 | JSON 文件 + 进程内字典 | SQLite / PostgreSQL + Redis 队列 |
| 并发 | 多项目可并行（每项目一个线程） | 跨进程 worker 池 |
| 重启续跑 | 进程重启后状态保留，但不会自动续跑 paused 项目 | 启动时扫描 `data/` 恢复 |
| 模型切换 | 硬编码 DeepSeek | 在 .env 中加 `LLM_PROVIDER` 切换 DeepSeek/Qwen |

---

## License

仅用于学习和原型演示。生产使用前请补齐：身份验证、速率限制、API Key 安全管理、日志脱敏、生产级持久化。
