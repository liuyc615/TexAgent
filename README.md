# TexAgent · 纺织行业智能客服 Agent

TexAgent 把库存查询、面料知识检索和人工审核放进同一个客服工作台。客户可以用自然语言提出带条件的需求，客服能看到每一步查了什么、依据来自哪里，以及为什么需要人工确认。

**Python 3.12 · FastAPI · LangGraph · PostgreSQL / pgvector · Redis / Celery · Vue 3**

[处理流程](#处理流程) · [系统架构](#系统架构) · [评测与复现](#评测与复现) · [本地启动](#本地启动)

## “超过”和“达到”如何改变执行计划

> 客户问「JX-220 19-4024 如果库存**超过** 1280 米，再查克重。」

这条消息包含两个任务，第二个任务取决于第一个任务的结果。假设可用库存恰好为 **1280 米**，[工作流测试](backend/tests/test_deepseek.py) 用三种情况验证 Agent 是否遵守客户的条件。

| 客户条件 | 库存查询结果 | 下一步 | 客服看到的草稿 |
|---|---|---|---|
| 超过 1280 米 | 1280 米 | 条件未满足，跳过规格检索 | 不包含克重 |
| 达到 1280 米 | 1280 米 | 条件满足，检索该型号的规格 | 包含 220 克的规格信息 |
| 超过 500 米 | 查不到库存记录 | 前置查询失败，停止后续步骤 | 不包含克重，提示核实 |

三种结果都交给客服审核。**条件未满足**说明有可靠的库存数据可以比较，**查询失败**说明无法判断条件是否成立。把两者分开，可以避免将“查不到”误报成“没货”。

## 处理流程

```mermaid
flowchart TD
    A[客户消息] --> B[识别意图与实体]
    B --> C{如何处理}
    C -->|缺少必要信息| D[追问型号或色号]
    C -->|单项查询| E[查询库存、订单或知识库]
    C -->|多步查询| F[校验计划与依赖]
    F --> G[按条件执行并核验结果]
    E --> H[检查证据与风险]
    G --> H
    H -->|低风险且策略允许| I[自动回复]
    H -->|多步、证据不足或高风险| J[客服审核或接管]
    J --> K[确认回复或按需建单]
```

图中展示 AI 托管会话的主要查询路径。客服接管后，可以继续获取内部建议。发送回复和创建工单是两个独立操作，所有外发均在本地模拟。

## 系统架构

```mermaid
flowchart LR
    UI[Vue 3 工作台] --> API[FastAPI]
    API --> AG[LangGraph 工作流]
    API -->|知识索引任务| Q[Redis 队列]
    Q --> W[Celery Worker]
    AG -->|查询与记录| DB[(PostgreSQL + pgvector)]
    W -->|写入索引| DB
    AG -.->|可选| LLM[DeepSeek]
```

会话请求同步返回处理结果，知识文件的向量索引交给后台任务。默认 Mock 模式无需模型密钥，未启用本地向量模型时使用关键词检索。

### 关键设计与源码

| 工程问题 | 处理方式 | 源码入口 |
|---|---|---|
| 哪些请求值得调用模型？ | 明确的库存问题直接走规则和数据库查询。多步任务默认用规则规划，可选模型规划。服务端校验只读工具、参数和依赖关系。 | [工作流](backend/app/services/agent_workflow.py) |
| 客户只补充色号怎么办？ | 在有效会话上下文中补齐型号，重新查询库存。只保留追问所需的条件，避免沿用旧库存数字。 | [会话记忆](backend/app/services/conversation_memory.py) |
| 如何避免引用错误规格？ | 按型号、可见性和有效期筛选知识。可选关键词与向量混合召回、RRF 融合及重排。规格冲突或依据不足时交人工核实。 | [知识检索](backend/app/services/knowledge_search.py) |
| 网络重试会重复建单吗？ | 服务端按操作标识校验重复请求，记录人工操作审计。客服可以按消息查看执行轨迹和引用依据。 | [人工操作](backend/app/api/human.py) |
| 并发请求如何控制费用？ | 模型调用前预留预算，按实际用量结算。单条消息和滚动 30 天总额分别受限，预算不足时停止云端调用。 | [模型预算](backend/app/services/model_budget.py) |

## 评测与复现

[2026-12-27 的 Mock 评测报告](samples/eval-report.json)记录了 **48/48 条合成用例通过**，包括 16 条校准、24 条验证和 8 条回归用例。[评测集](samples/eval.jsonl)覆盖意图、路由、禁止查询、回复内容和自动发送等检查。

| 用例 | 验证重点 |
|---|---|
| `R01` 多轮补充库存条件 | 先问“还有货吗”，再补色号和品名。前两轮澄清，最后一轮才查库存。 |
| `R04` 库存查询超时 | 转人工核实，禁止回复“无库存”或给出未经确认的数量。 |
| `V15` 不同光源下出现色差 | 提示同一光源下核对，避免直接认定染错或触发库存查询。 |

报告记录了 **0 次预期依据缺失、0 次自动发送决策不符**，同时累计召回 **8 条预期集合外的对客引用**。额外召回单独统计，仍需检查相关性。该报告衡量当时的 Mock 规则表现，无法据此推断真实模型的准确率或线上解决率。

开头的多步规划案例来自开发中的工作流，独立于上述历史报告。复现前请确认当前版本包含 `WorkflowTests.test_plan_threshold_and_dependency`。安装依赖后，从项目根目录运行以下离线测试，无需启动数据库或调用云端模型。

```powershell
Set-Location backend
uv run python -m unittest discover -s tests -p "test_deepseek.py" -k test_plan_threshold_and_dependency -v
```

## 本地启动

准备 Node.js 20+、uv 和 Docker Compose。两个 PowerShell 终端均从项目根目录开始。

**终端一 · 启动数据库和 API**

```powershell
docker compose up -d --wait db redis
uv sync --locked
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
Set-Location backend
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8010
```

**终端二 · 启动工作台**

```powershell
npm ci
npm run dev
```

打开 Vite 输出的地址，选择「客服」快捷登录。进入「智能会话」，试问 **“JX-220 的门幅是多少？”**，再查看本轮引用的知识。

[本地 API 文档](http://127.0.0.1:8010/docs) · [模型配置、知识索引、完整评测与账号管理](backend/README.md)

**演示边界**　客户、库存和订单均为合成数据，尚未对接真实消息渠道或企业 ERP、WMS 系统。
