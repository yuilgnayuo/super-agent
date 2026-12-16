# ReAct / Plan-Execute-Reflect 范式详细架构分析

>
> 前置区分：
>
>
> - **ReAct**：Think-Act-Observe 单轮循环（一步一想，边做边想），2022 Google 论文原版；
> - **Plan-Execute-Reflect（PER）**：ReAct 的增强变种，**先整体规划 → 批量执行子步骤 → 集中反思修正**；
    > 很多工程文档会把二者放一类：都属于**LLM 闭环自主推理范式，无固定状态机，由大模型自主决定下一步动作**，和 LangGraph 这种外部定义状态图的架构是本质区别。

论文原文：ReAct: Synergizing Reasoning and Acting in Language Models（[https://arxiv.org/abs/2210.03622](https://arxiv.org/abs/2210.03622)）

## 一、核心设计思想

LLM 天然擅长推理，但纯文本推理容易幻觉、脱离现实；工具（搜索、DB、API）可以拿到真实世界观测。
ReAct 的核心假设：

>
> **推理轨迹（Thought） + 外部动作（Action） + 环境观测（Observation）交替穿插，模拟人类解决问题的思路；推理不再只在模型内部完成，而是和外部环境交互耦合。**

原版 ReAct：**没有独立前置规划阶段**，每一轮只思考“我下一步该做什么”，一步一思考。
PER（Plan-Execute-Reflect）在 ReAct 之上增加一个顶层规划环节：

1. 先一次性拆解目标生成任务计划
2. 按计划连续执行一批动作、收集观测
3. 拿到一批结果后统一反思：计划是否失效、是否要重排/新增子任务

>
> 一句话对比：
>
>
> - ReAct：`思考 → 做一步 → 看结果 → 再思考下一步`（增量式、在线决策）
> - PER：`一次性出完整计划 → 批量执行N步 → 复盘反思，按需重规划`（批式、阶段性决策）

---

## 二、ReAct 基础架构（原版）

### 2.1 组件清单

```
User Query
    ↓
┌─────────────┐
│ LLM Reasoner│ ← 【Thought 推理模块】输出自然语言思考过程
└──────┬──────┘
       ↓（输出结构化 Action）
┌─────────────┐
│ Tool Router │ ← 动作解析器：解析工具名、参数，校验参数合法性
└──────┬──────┘
       ↓
┌─────────────┐
│ Tool Env    │ ← 外部环境：搜索、SQL、MCP、文件、计算器等
└──────┬──────┘
       ↓（返回 Observation 观测，原始返回结果）
┌─────────────┐
│ Context Buffer │ ← 会话上下文，追加 Thought/Action/Observation，循环喂回LLM
└──────┬──────┘
       ↓ 循环，直到LLM输出Final Answer（终止信号）
```

### 2.2 标准三元组（ReAct 最核心数据单元）

每一轮循环追加一条记录到上下文：

1. **Thought（思考）**：模型内部推理文本，解释为什么要执行这个动作>
> 例：用户要查2026上海平均气温，我需要调用天气查询工具，参数location=上海，year=2026
2. **Action（动作）**：结构化工具调用>
> `weather_api(location="上海", year=2026)`
3. **Observation（观测）**：环境返回的真实结果，模型**不能篡改**，是事实锚点>
> `{"avg_temp":18.2, unit":"℃"}`

循环终止条件：LLM 输出 `Final Answer:`，不再输出 Action。

### 2.3 执行时序示例（原版ReAct）

```
Question：上海今年10月平均气温比去年高多少？
Thought 1：我需要先查2025-10上海平均气温
Action 1：weather(location=上海, month=10, year=2025)
Observation 1：2025-10上海平均气温：17.1℃
Thought 2：再查2026-10上海平均气温
Action 2：weather(location=上海, month=10, year=2026)
Observation 2：2026-10上海平均气温：18.3℃
Thought3：做减法 18.3 -17.1 =1.2
Action3：calculator(18.3 - 17.1)
Observation3：1.2
Final Answer：高1.2℃
```

>
> 重点：**每一步动作都由LLM自主决定，没有外部状态机约束下一步能走什么节点**。

---

## 三、Plan-Execute-Reflect（PER）增强架构

PER 是工程上对 ReAct 最常用的改良，适合多步骤、长任务，避免 ReAct 一步一步来回调用浪费 token。

### 3.1 分层三段式结构

1. **Plan 规划阶段（顶层LLM）**
   输入：用户目标 + 可用工具列表
   输出：结构化子任务列表、依赖顺序、预期校验标准

>
> 例：任务：统计近两月上海浦东外卖投诉，子任务1查投诉数据表schema，子任务2写SQL过滤时间，子任务3聚合统计，子任务4生成结论
> 特点：**规划阶段不调用工具，只做拆解**
2. **Execute 执行阶段（执行器）**
   按计划顺序，批量执行子任务，复用ReAct循环；
   每个子任务内部依然可以小范围 Thought-Action-Observation；
   执行器负责捕获异常：工具报错、参数不存在、权限拒绝，全部收集成观测日志，**不立刻中断整体流程**。
3. **Reflect 反思/校验阶段（反思LLM）**
   输入：原始计划 + 全部子任务观测结果 + 失败日志
   反思模块做4件事：
    - ✅ 校验：当前结果是否满足原始目标？信息够不够？
    - 🧐 诊断：哪个子任务失败？失败原因是计划错了、参数错了、工具不可用？
    - 🔁 重规划：局部调整计划、新增子任务、跳过无效步骤
    - 🛑 终止：信息充足，输出最终答案

### 3.2 PER 数据流简图

```
User Goal
    ↓
【Planner LLM】 → TaskPlan[subtask1, subtask2, subtask3...]
    ↓
Executor（内部是ReAct循环）
    ↓
Batch Observations（一堆子任务结果+报错）
    ↓
【Reflector LLM】
    ├─ 达标 → Final Answer
    └─ 不达标 → 更新TaskPlan，回到Executor循环
```

>
> 典型工程实现：BabyAGI、早期 AutoGPT、很多内部自研Agent 都是 PER 范式。

---

## 四、关键能力、优点

### ✅ ReAct 原生优势

1. **推理和动作天然对齐**：Thought 可审计，每一步工具调用都有理由，方便调试、打Trace；
2. **泛化强**：不需要提前写状态分支，给新工具就能自主选择调用，适合开放未知任务；
3. **轻量化，依赖少**：不需要外部图引擎、持久化状态组件，最小Demo几十行代码就能跑（Smolagents就是典型）；
4. **观测作为事实约束**：降低纯内部推理的幻觉，外部返回的Observation会修正模型错误猜想。

### ✅ PER 额外优势

1. **减少LLM轮次、节省token**：不用一问一动作，批量执行；
2. **长任务更可控**：顶层计划相当于“目标锚”，缓解长循环漂移；
3. **集中故障复盘**：反思阶段统一识别连续失败，而不是每一步盲目重试。

---

## 五、本质缺陷（非常重要，选型重点）

>
> 这也是为什么复杂生产场景后面转向 LangGraph 状态机、Supervisor多Agent的根本原因

### 1. ReAct（原版）缺陷

1. **长任务漂移（最致命）**：循环轮次多了，模型忘记最初目标，开始乱调用无关工具；上下文越长越明显；
2. **单步局部最优，全局不一定最优**：只看上一步观测，没有全局视野，容易陷入局部死循环（反复调用同一个工具）；
3. **没有原生断点、暂停能力**：上下文丢了，整个任务直接作废；没有独立状态存储，所有状态塞在prompt里；
4. **LLM自主决策不可控**：模型可能主动调用高危工具（删库、执行shell），没有外部强制路由、白名单拦截；
5. **终止判断不稳定**：有时候明明信息够了还继续调用工具，或者信息不足就提前输出Final Answer。

### 2. PER 依然存在的短板

虽然加了顶层计划，但**计划本身也是LLM生成的，计划本身就会幻觉、写错依赖**；
反思模块同样依赖LLM自评，自检能力不可靠：经常看不出结果是错的。

>
> 核心共性：**控制权在LLM，不在框架**。框架只是循环外壳，分支、终止、重试全部交给模型判断。
> 对比：LangGraph 控制权在代码里，节点、边、终止条件是开发者硬编码的，更稳定。

---

## 六、边界：什么时候适合用 ReAct / PER

✅ 适合场景

- 轻量工具Agent、POC、学习、内部小工具（查询、简单数据统计）
- 任务步骤不确定、工具集合经常新增、不想维护复杂状态图
- 需要可解释思考链路，每一步要保留Thought审计日志

❌ 不适合场景

- 金融、支付、数据库高危操作（不可控的自主动作风险太高）
- 固定业务流程、有审批节点、强制HITL人工介入、强SOP
- 超长任务（几十次以上工具调用，漂移概率极高）
- 需要稳定断点续跑、严格的分支逻辑、重试策略

---

## 七、工程落地扩展点（主流改造手段）

原生ReAct太裸，生产使用一般叠加这些模块：

1. **Tool Schema 强校验层**：不管LLM输出什么Action，先JSON Schema校验，非法参数直接拦截，不丢给工具；
2. **循环次数硬上限**：最大循环轮次（比如15轮），超过直接强制终止，防止死循环；
3. **Observation 摘要压缩**：工具返回大文本（大SQL结果、长网页），先摘要再塞进上下文，控制token；
4. **独立记忆层外挂**：Episodic记忆、向量检索，不要全部塞进对话上下文；
5. **安全沙箱 + 权限标签**：工具打标签（safe / danger），高危工具必须走人工审批，LLM无权直接触发；
6. 混合架构：顶层用Supervisor（固定路由），子任务内部使用ReAct执行。

---

## 八、参考实现 & 源码对照

1. HuggingFace Smolagents：最纯粹的 ReAct 实现，代码极简，适合阅读源码理解原版逻辑
   [https://github.com/huggingface/smolagents](https://github.com/huggingface/smolagents)
2. 原版ReAct 论文 + 示例：[https://arxiv.org/abs/2210.03622](https://arxiv.org/abs/2210.03622)
3. BabyAGI：经典 PER（Plan-Execute-Reflect）开源原型

## 九、Mermaid 流程图（ReAct原版）

```
flowchart LR
    Q[用户Query] --> LLM[LLM Reasoner<br/>输出Thought + Action]
    LLM --> Parser[Action解析器]
    Parser --> Tool[Tool / MCP Server<br/>执行动作，返回Observation]
    Tool --> Buffer[上下文Buffer<br/>追加 Thought/Action/Observation]
    Buffer -->|循环送入LLM| LLM
    LLM -->|输出Final Answer| END[输出结果，终止]
```

## 十、Mermaid 流程图（PER）

```
flowchart LR
    U[用户目标] --> P[Planner LLM<br/>生成子任务计划]
    P --> E[Executor<br/>内部ReAct循环批量执行]
    E --> O[批量观测结果+报错]
    O --> R[Reflector LLM<br/>校验&反思]
    R -->|信息充足| A[Final Answer]
    R -->|需要调整计划| P
```

如果你需要，我下一步可以：

1. 给一份可直接跑的 **Smolagents ReAct最小Demo（Python + MCP工具调用）**
2. 或者继续对比下一个范式：LangGraph 状态机架构，和ReAct做横向差异对比