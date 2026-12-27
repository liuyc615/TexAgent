# DeepSeek 接入与验收

## 1. 交付范围

DeepSeek HTTP 客户端、LangGraph 节点接入、结构化输出校验、故障回退、用量与费用记录、脱敏配置接口和前端 Trace 展示已实现。配置模板默认 `AI_MODE=mock`。早期集成测试使用模拟供应商响应，后续单条真实合成请求已成功，范围详见第 8 节。本文历史测试记录与后续真实测试分别说明。

业务批次继续使用 AI 生成的客户、产品、订单、库存和知识。`AI_MODE=live` 仅启用云端语言模型。创建批次时仍使用 `mode=mock`，批次的 `mode=live` 尚未开放。模型开关与企业业务数据接入相互独立。

本轮默认只在回复生成节点调用模型。意图识别由规则处理，可显式启用模型辅助识别。未实现 Pro 自动路由、摘要和多轮记忆。

## 2. 工作流

```mermaid
flowchart TD
    A[客户模拟消息] --> B{会话已由人工处理或待接管}
    B -->|是| C[跳过模型与业务查询]
    B -->|否| D[规则识别意图和实体]
    D --> E{启用模型辅助识别}
    E -->|是| F[DeepSeek JSON 意图结果及校验]
    E -->|否| G[按规则选择必要查询]
    F --> G
    G --> H{是否需要查询}
    H -->|需要| I[库存或知识或当前客户订单]
    H -->|无需| J[风险检查]
    I --> J
    J --> K{库存 问候 澄清或转人工}
    K -->|是| L[确定性回复或跳过生成]
    K -->|否 且 AI_MODE=live| M[DeepSeek 生成结构化草稿]
    K -->|否 且 AI_MODE=mock| N[规则回复]
    M --> O{输出校验通过}
    O -->|通过| P[云端草稿待客服审核]
    O -->|失败或调用异常| Q[规则草稿待客服审核并记录降级原因]
    C --> R[保存 AI Run 和 Trace]
    L --> R
    N --> R
    P --> R
    Q --> R
```

- 模型辅助识别默认关闭。启用后要求置信度至少 0.8，实体须符合当前消息规则提取结果。高风险规则和明确库存诉求优先。
- 库存仅在客户明确询问且产品型号与色号齐全时查询。库存 API 成功响应仍只有 `available_quantity`、`updated_at` 两个字段。库存回复不调用生成节点。
- 待接管会话完全跳过模型与业务查询。客服接管后默认进入 `human_copilot`，客户消息继续入库，AI 只生成客服可见的内部辅助建议，不自动发送、不查库存、不建单。客服可切换为 `human` 完全关闭 AI 辅助。
- 自由生成的云端回复首版统一进入 `review`。这是本轮实施决定，后续通过独立质量评测后再讨论自动发送范围。
- 问候、库存和澄清保留确定性处理。模拟渠道外发仍只写本地数据库。
- 自动路线的模拟外发消息与 Run、Trace 在同一事务保存，同消息复用不会重复外发。人工确认发送后清除待发送草稿。时间线返回 `automated` 区分规则自动回复与客服确认回复，刷新后仍可恢复。
- 模型不能调用工具、创建工单、分派、退款或发送消息。人工动作仍走独立确认接口。

## 3. 本机启用

首次初始化时，参照 `backend/README.md` 安装依赖并复制 `.env.example`。已有 `.env` 时只补充字段，避免覆盖数据库或其他配置。

在 `backend/.env` 填入以下配置。Key 仅保存在后端本地文件中，不放进前端、不提交版本库，也无需发到聊天中。

```dotenv
AI_MODE=live
DEEPSEEK_API_KEY=替换为自己的API_Key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_ENABLE_UNDERSTANDING=false
DEEPSEEK_TIMEOUT_SECONDS=20
DEEPSEEK_MESSAGE_BUDGET_CNY=0.02
DEEPSEEK_TEMPERATURE=0.1
DEEPSEEK_MAX_TOKENS=800
```

当前默认模型名与调用参数依据 [DeepSeek Chat Completions 文档](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 和 [模型与价格文档](https://api-docs.deepseek.com/quick_start/pricing/)。模型名称和价格可能变化，部署前应再次核对官方页面。

在 `backend` 目录执行迁移并启动后端。

```powershell
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8010
```

当前数据库迁移头为 20261227_0027。模型调用摘要保存在 ai_runs.model_metadata.calls。旧 estimated_cost 列保留为历史美元值，不换算、不纳入人民币累计。修改环境配置后须重启后端，前端热更新不会刷新后端已缓存的配置。

前端根目录运行 `npm run dev -- --host 127.0.0.1 --port 4173`。Vite 默认将 `/api` 转发到本机 8010 端口。

通过 `GET /api/v1/ai/config` 或 AI 配置页面确认 `ai_mode=live`、`configured=true`。这个接口只检查配置，不调用供应商。`connectivity_verified=false` 表示尚未通过此接口验证连通性。

启用后，选择仍为 AI 处理状态的会话，提交一条新的规格问题，例如“JX-220 的成分和克重是多少？”。查看新 AI Run 和 Trace 中的模型状态、证据引用、用量及错误码。已有人工会话不会再次调用模型。相同消息会复用已有 Run，切换模式后也不会重新执行旧消息。

真实云端首次试用应仅输入合成数据。服务端同时要求单条消息上限和 `DEEPSEEK_ROLLING_BUDGET_CNY` 滚动 30 天上限。滚动额度跨所有批次和用户共享，按 PostgreSQL advisory transaction lock 原子预留，已知费用结算后回填，未知费用保留预留值。预算预留基于请求体字节数和最大输出量的保守估算，实际费用仍以供应商用量和账单为准。

## 4. 配置说明

| 字段 | 默认值或含义 |
| --- | --- |
| `AI_MODE` | `mock`，只有 `live` 才允许模型请求 |
| `DEEPSEEK_API_KEY` | 空，缺少密钥时零网络调用并回退 |
| `DEEPSEEK_BASE_URL` | HTTPS 地址，可包含 `/v1`，禁止 URL 凭据、query 和 fragment |
| `DEEPSEEK_MODEL` | `deepseek-flash`，服务端配置 |
| `DEEPSEEK_ENABLE_UNDERSTANDING` | `false`，开启后单条消息最多增加一次意图调用 |
| `DEEPSEEK_TIMEOUT_SECONDS` | `20`，单轮模型请求共享截止秒数，范围大于 0 且不超过 120 秒 |
| `DEEPSEEK_MESSAGE_BUDGET_CNY` | 无默认值。必须显式设定大于 0 的单条客户消息人民币预算，否则不调用云端 |
| `DEEPSEEK_ROLLING_BUDGET_CNY` | 无默认值。必须显式设定大于 0 的全局滚动 30 天人民币预算，否则不调用云端 |
| `DEEPSEEK_TEMPERATURE` | `0.1`，范围 0～2 |
| `DEEPSEEK_MAX_TOKENS` | `800`，输出 token 上限，范围 64～4096 |
| `DEEPSEEK_INPUT_CNY_PER_MILLION` | 可选，缓存未命中输入单价，人民币/百万 token |
| `DEEPSEEK_CACHED_INPUT_CNY_PER_MILLION` | 可选，缓存命中输入单价，人民币/百万 token |
| `DEEPSEEK_OUTPUT_CNY_PER_MILLION` | 可选，输出单价，人民币/百万 token |

当前示例使用 DeepSeek 官方中文价格页的高峰价 2 / 0.04 / 8 元每百万 token。演示版固定该档，不自动按时段切换。官方价格见[模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。旧配置键 `DEEPSEEK_*_COST_PER_MILLION` 不再读取，避免误用美元值。

每条客户消息共用 DEEPSEEK_MESSAGE_BUDGET_CNY 预算。服务端用请求体 UTF-8 字节数、最大输出 token 和较高输入单价预留费用。理解、生成及其一次重试都从同一额度扣减预留。另以 DEEPSEEK_ROLLING_BUDGET_CNY 限制任意滚动 30 天窗口中的已结算费用与未完成预留总额。缺少任一预算或人民币输入、输出单价时，在网络请求前阻止调用。缓存单价可选，缺少时预算按普通输入单价预留。

模型阶段共享 DEEPSEEK_TIMEOUT_SECONDS 截止时间。网络和临时服务错误、无效结构或空响应可追加一次调用，只有预算仍足够才重试。凭据、余额和限流错误不重试。自动重试不包含重定向。

## 5. 输出、降级和人工确认

客户端通过 `httpx` 请求 `/chat/completions`，明确关闭 thinking，请求 `json_object` 输出，并在 Prompt 中提供 JSON Schema。只解析最终 `content`，忽略供应商可能返回的推理字段。

意图结果使用 `IntentPrediction` 校验，草稿使用 `ReplyPrediction` 校验。拒绝额外字段、未知意图、非法实体、不完整输出、拒答、工具调用、空正文和无效 JSON。

草稿还检查证据引用、数字来源、人工核实措辞和未经执行的动作声明。上述校验不能证明语义真实或完全阻止提示注入，因此云端草稿仍需人工审核。

| 情况 | 处理 |
| --- | --- |
| 缺少密钥 | 不访问网络，记录 `MISSING_API_KEY` |
| 超时或临时网络异常 | 预算允许时重试一次，记录各次调用。仍失败则回退，记录错误类别 |
| 401、402、429 或重定向 | 立即回退，不重试，记录错误类别 |
| 临时 5xx | 预算允许时最多重试一次 |
| 预算未配置、单价缺失或预留超限 | 零网络调用，记录 BUDGET_NOT_CONFIGURED、BUDGET_PRICE_UNCONFIGURED 或 BUDGET_EXCEEDED |
| finish_reason 非 stop | 回退，记录 `INCOMPLETE_COMPLETION` |
| 输出 schema 错误 | 回退，记录 `INVALID_MODEL_OUTPUT` |
| 证据、数字或动作校验失败 | 保留规则草稿并记录对应拒绝原因 |

生成节点尝试云端调用后，即使失败，也保持人工审核路线。辅助识别失败则保留规则意图，由既有策略继续处理。

前端防止连续点击重复提交。已连通后端或已读取 live 配置时，请求结果无法确认不会再生成本地替代回复，页面提示刷新核对消息和 Trace。完全离线的 Mock 展示仍可使用本地规则。

## 6. Trace 与成本

前端入口位于“智能会话”的对话区顶部，包含“处理轨迹 Trace”按钮及其下方常显的轨迹提示条。点击“查看处理轨迹”可打开详情，查看 Trace ID、Run ID、中文节点名、状态、耗时、错误码及可展开的输入输出摘要。打开或重新加载轨迹只调用读取接口，不运行模型。

界面明确区分预设演示轨迹、本地演示轨迹和后端执行记录。后端读取失败时显示错误提示，有缓存时标明缓存来源。预设轨迹不显示虚构的后端 ID 或耗时。

`ai_runs.model_metadata.calls` 保存每个模型节点的脱敏摘要。

- 请求模型名、供应商返回的模型名、Prompt 版本和节点名称。
- 状态、错误码、是否尝试请求及耗时。
- 输入、输出、缓存命中 token 与 `usage_known`。
- 配置单价快照、人民币费用估算和费用状态。

Trace 不保存 API Key、完整 Prompt、原始供应商报错正文或模型推理内容。客户输入和业务消息仍按原设计保存在演示数据库中。

估算公式为 `(未命中输入token × 未命中输入单价 + 命中输入token × 命中输入单价 + 输出token × 输出单价) / 1,000,000`。

模型输出被拒绝时仍保存供应商已返回的用量，因为被拒绝的生成也可能计费。缺少 usage 或所需单价时，`estimated_cost_cny` 为未知，汇总通过 `cost_is_complete=false` 和 `unpriced_call_count` 提示费用不完整。已知金额合计可以为零，这不能代表未知调用免费。运营概览新增输入和输出 token 合计。

Trace 和 Run 为新调用返回 `estimated_cost_cny` 与 `currency=CNY`。历史美元调用仍保留旧字段，并通过 `legacy_usd_call_count` 单列，不兑换也不并入人民币金额。

单价由配置提供，暂不自动根据峰谷时段、模型版本和账单变化更新。真实支出以供应商账单为准。客户端不重试，但云端完成后应用进程意外退出可能导致未保存费用，再次人工执行也可能重复计费，当前未实现跨供应商的账单对账。

## 7. API 契约与代码位置

| 内容 | 位置或接口 |
| --- | --- |
| 脱敏配置 | `GET /api/v1/ai/config` |
| 入站指定会话 | `messages:ingest` 可选 `conversation_id`，校验批次、客户、渠道和渠道账号 |
| AI Run | 原 Run 查询响应新增 `model_metadata` |
| Trace | 原 Trace 查询返回模型摘要及降级错误码 |
| 费用汇总 | `analytics/overview` 增加 token、费用完整性与未计价次数 |
| HTTP 客户端 | `backend/app/services/deepseek.py` |
| 编排与业务约束 | `backend/app/services/agent_workflow.py` |
| 配置 | `backend/app/core/config.py`、`backend/.env.example` |
| 预算预留与重试 | `backend/app/services/deepseek.py`、`backend/app/services/agent_workflow.py` |

`设计/openapi.json` 保留为目标设计契约。`设计/openapi-implemented.json` 是从当前 FastAPI 路由导出的实现快照，包含已实现路径和请求结构。部分响应仍使用通用字典类型，因此该快照尚不足以生成完整的前端响应类型。

在 `backend` 目录通过 `python -m app.export_openapi` 更新实现快照，无需连接数据库或云端。

## 8. 验收方法与结果

历史接入测试记录保留供对照。当前数据库迁移头为 20261227_0027，模型预算预留以 `model_budget_reservations` 持久化。

- 31 条离线单元测试覆盖请求格式、schema、HTTP 错误、超时、实体约束、规则优先、人工会话跳过、库存确定性、证据校验、用量和价格快照。
- 12 条 PostgreSQL API 集成测试覆盖草稿持久化、消息幂等、Trace、人工接管后的 AI 辅助、关闭辅助、指定会话与客户范围、库存两字段、费用缺失、429 回退、自动回复持久化与重复请求复用，以及人工发送权限、幂等和审计。
- 集成测试使用真实本机 PostgreSQL 和模拟供应商响应，应用提交位于测试外层事务内，测试结束回滚。未向真实 DeepSeek 发请求。
- 本轮前端已验证配置页 Mock 状态、V02 指定会话库存查询、后端 Trace 展示，以及自动回复在刷新后仍保留且不会变为待发送草稿。库存卡片仅采用当前 Trace 的成功结果。浏览器核对使用本地合成数据，未验证真实 DeepSeek 草稿的页面交互。
- 48 条业务评测集属于 Mock 规则评测。当前报告记录 48/48 通过、0 条暂不支持，并生成 52 条逐轮 Trace。这些结果验证确定性 Mock 规则，不能作为真实 DeepSeek 质量结论。真实模型质量评测仍后置，单次 live 合成请求不构成质量评测。

最终合并运行共 41 条测试全部通过，未跳过数据库测试。本机 `.venv` 的 Python 3.12 可以在正常本机权限下运行。验收启动的后端进程通过进程环境强制 `AI_MODE=mock`，未改动本机 `.env`。需要启用云端时，应按第 3 节配置后重新启动后端。

### 后续单次真实调用记录

后续在用户已配置的本机密钥下，直接使用合成客服内容对 DeepSeek 客户端发起一次短请求。通过临时 `AI_MODE=live` 参数执行，未修改 `.env`。请求耗时约 1.1 秒，HTTP 响应成功，供应商返回 `deepseek-flash`，用量为输入 198 token、输出 18 token，结构化回复校验通过。由于未配置计价单价，本次费用状态为 `pricing_unconfigured`。此项只验证客户端到模型接口，未经过正在运行的本机 FastAPI 服务、Vue 页面和数据库，因此不等于端到端验收。回复正文未作为业务结果展示或用于评测。

2026-12-26 又通过本机 FastAPI live 服务提交一条合成规格咨询，问题为 JX-220 的成分和克重。DeepSeek 完成一次回复生成，返回草稿“JX-220 的成分为纯棉（纯棉精梳汗布），克重为 220 克/平方米，门幅 165 厘米。”Run 状态为 `waiting_review`，路线为 `review`。数据库确认模型调用成功，输入 396 token、输出 52 token，人民币估算费用为 ¥0.001208，Trace 包含 5 个事件。草稿未发送给外部渠道。此次验收覆盖服务端 API、模型、数据库与 Trace，未经过 Vue 页面，且只使用一条合成样例，不代表模型质量或供应商账单对账通过。

随后在 Chrome 的 Vue 工作台中登录同一演示账号并打开该会话。页面成功读回待审核草稿和 Trace，显示 1 次模型调用、5 个步骤及“尚未发送”；浏览器控制台无错误或警告。此页面核对只读取已保存结果，没有再次调用模型。

随后通过 Vue 工作台发起新的合成 live 请求：“请核对一下 JX-145 速干网眼布的成分和门幅。” 页面读回 1 次模型调用、5 个步骤、规格依据 `K04@1`，草稿为全涤、门幅 155 厘米。客服在确认框中确认后，工作台显示本地模拟收件箱已记录回复。应用显示没有真实渠道连接，因此此动作只验证批次内模拟发送。该样例不代表模型整体质量或供应商账单核对结果。

同日，前端生产构建通过，后端共 81 项单元与 PostgreSQL 集成测试全部通过，未跳过数据库测试。`uv run alembic check` 报告无新增迁移操作。

在 `backend` 目录执行以下命令复测。

```powershell
python -m unittest discover -s tests -p test_deepseek.py -v
$env:RUN_DB_TESTS='1'
python -m unittest discover -s tests -p test_deepseek_db.py -v
Remove-Item Env:RUN_DB_TESTS
python -m alembic check
```

## 9. 后续边界

一次真实合成 API 请求已验证服务端入站、模型生成、Run/Trace 持久化和人民币估算费用。Vue 页面也已直接提交合成 live 请求，并确认写入本地模拟收件箱。账户额度与供应商账单核对、限流与延迟分布、真实质量评测仍待验收。当前仍采用同步处理，没有历史摘要、完整熔断或全局请求限流。跨批次滚动 30 天模型费用预留上限已实现。SSE 为按需求评估的扩展，当前前端使用同步 REST 和状态重读。

本地 BGE 权重仍未配置，知识检索可以独立回退关键词规则。真实 ERP/WMS/CRM/MES、客户渠道、登录鉴权和完整 RBAC 尚未接入，禁止据此宣称项目已具备生产上线条件。
