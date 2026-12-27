# TexAgent

TexAgent 是面向纺织行业的智能客服 Agent 演示项目，名称取自 Textile 和 Agent。业务界面继续使用中文。既有文档文件名、代码包名和数据库名称保留原值。

面向面试展示的 AI 生成数据客服工作台，当前包含 Vue 3 前端和 FastAPI 后端。项目中的客户、产品、订单、库存、知识和消息均为合成演示数据，不代表锦祥纺织科技的真实业务数据。

## 当前阶段

- P0 项目基线、P1 后端底座、P2 模拟数据与查询接口已经完成。
- P3 已接入 LangGraph 确定性 Mock 工作流、库存按需查询、知识检索分支、AI Run 与 Trace 持久化。
- P4 后端人工接管、人工接管后的 AI 辅助、确认发送、确认建单和工单分派接口已实现并通过基础 API 验收。Vue 工作台已接入 FastAPI 适配层，工作台需要连接后端，离线或鉴权失败时不加载本地样例。已连通后端时，提交结果不明会提示核对，不产生本地替代回复。前端接管、AI 辅助建议、指定库存会话入站和后端 Trace 已浏览器验证。
- P5 运营概览、成本统计和演示级角色写权限边界已实现。P6 启动说明和面试演示脚本见 [P5/P6 交付文档](设计/11-P5运营概览与P6演示交付.md)。
- 当前交付范围包含 P0～P6 的 Mock 演示闭环。P3 工作流、库存按需查询、服务端多轮澄清上下文、知识检索、AI Run、Trace 和 48 条 Mock 评测已落地。P4 的客服接管、交回 AI、确认发送、确认建单、工单草稿版本、工单事件、分派、基础工单状态推进、操作审计，以及客服从客户档案发起带确认的模拟会话已落地。P5 运营概览、成本估算和历史工单排除口径已落地。站内工单提醒支持个人已读确认，外部通知和企业单点登录仍属于后续范围。
- DeepSeek 接入代码已完成。Vue 工作台已直接发起合成 live 请求，显示 1 次模型调用、5 步 Trace 和 K04@1 规格依据，客服确认后写入本地模拟收件箱，没有真实渠道发送。样例只覆盖一次请求，真实质量评测和供应商账单核对仍待验收。48 条 Mock 评测现已全部执行且通过，报告见 [AI 评测设计](设计/04-AI评测设计.md)。示例配置默认 `mock`，本机实际配置由 `backend/.env` 决定。启用方式见 [DeepSeek 接入与验收](设计/12-DeepSeek接入与验收.md)。

## 知识文件导入

在 `backend` 目录运行 `uv run alembic upgrade head` 升级至当前迁移头。管理层登录后进入“知识库”，选择 PDF、DOCX、Excel（.xlsx）、CSV、Markdown 或 TXT，逐段核对正文与来源。勾选分组后保存为内部草稿，单独审核发布或停用版本后才可控制检索范围。扫描 PDF 需预先完成 OCR。

客服和管理层可在“知识库 → 知识试搜”选择客户消息、检索范围和本次 Top K，查看命中片段、来源位置、分数及重排状态。试搜不会生成或发送回复。

最终 Top K 由 `backend/.env` 中的 `KNOWLEDGE_TOP_K` 控制，默认 5，可设 1～10。关键词候选最低覆盖率由 `KNOWLEDGE_MIN_LEXICAL_SCORE` 控制，默认 0.1，低于阈值的词项候选不作为证据。混合检索与本地 Reranker 的启用步骤见[后端说明](backend/README.md)，切片规则和接口见[知识库实现设计](设计/15-知识库实现设计.md)。

## P7 账号与权限

本机启动后打开 Vite 输出的地址。登录页提供客服、管理层、技术和质检、销售、生产计划五个快捷入口。通过右上角账号菜单退出后可换角色。开发环境的五个演示身份共用独立的合成数据批次，管理层演示账号没有用户管理权限。

要使用密码登录和用户管理，请先升级数据库，再在项目根目录运行以下命令。终端会提示设置管理员用户名与密码，不提供预置管理员密码。

```powershell
Set-Location backend
uv run alembic upgrade head
uv run python -m app.services.accounts
```

在管理员账号下进入“用户管理”即可创建业务账号、授权、停用或重新启用账号。初次使用的密码账号与演示账号各自使用单独的批次，历史数据保留。详细配置见[后端说明](backend/README.md#p7-身份认证和权限)。

## 当前技术基线

工单中心展示本人权限范围内的 SLA 和处理记录提醒，未读优先，最多显示 100 条。顶栏数字统计全部未读提醒。点击“确认已查看”仅保存当前用户的已读状态，其他成员的状态、工单进度和 SLA 均保持不变。已读记录复用操作审计，无需新增数据库迁移。

前端继续采用 **Vue 3 + Vite**，搭配 Vue Router、JavaScript、Vue 响应式状态、Fetch API 适配层和自定义 CSS。TypeScript、Pinia、Vue Query、Element Plus、ECharts 与 SSE 均为按需求评估的扩展，不要求整栈迁移。

当前实现、早期清单调整、待验证事项和优化顺序统一见 [技术基线与优化清单](设计/13-技术基线与优化清单.md)。小批量 live 质量评测和本地 Reranker 实测按计划后置，当前先继续补齐设计中的功能缺口。

Trace 的按轮关联、执行详情、来源展示、权限脱敏和配置策略见 [Trace 可配置优化说明](设计/16-Trace可配置优化说明.md)。

## 本地启动

需要 Node.js 20+ 或 22+、uv 和 Docker Compose。uv 按 `.python-version` 使用 Python 3.12，并把后端虚拟环境放在项目根目录的 `.venv`。先启动 PostgreSQL 16 与 pgvector：

```powershell
docker compose up -d db
```

后端初始化和启动步骤见 [后端 README](backend/README.md)。前端在项目根目录执行：

```powershell
npm install
npm run dev
```

前端构建使用 `npm run build`。API 文档在服务启动后访问 `/docs`。

`设计/openapi.json` 是目标接口设计。`设计/openapi-implemented.json` 是当前 FastAPI 已实现接口快照，可在 `backend` 目录执行 `uv run python -m app.export_openapi` 更新。

## P3 工作流行为

入站消息经过 `understand → route → query（按需）→ risk_check → compose`。只有明确库存意图且同时识别产品型号和色号时才查可用库存。质量投诉、订单核实、未知问题、知识无命中、过期库存进入待人工处理路线。Mock 自动路线会记录演示外发消息，人工路线只生成回复草稿。正式发送和建单必须由客服确认。

完整验收记录见 [P3 工作流与检索](设计/09-P3工作流与检索.md) 和 [P4 人工流程与工单](设计/10-P4人工流程与工单.md)。总设计方案见 [产品设计文档](智能客服Agent_产品设计文档.md)。

## 演示限制

### 人民币成本

当前成本展示、用量快照和汇总均使用 CNY，`.env` 通过 `DEEPSEEK_INPUT_CNY_PER_MILLION`、`DEEPSEEK_CACHED_INPUT_CNY_PER_MILLION`、`DEEPSEEK_OUTPUT_CNY_PER_MILLION` 配置每百万 token 的人民币单价。示例采用官方高峰价 2 / 0.04 / 8，不自动切换峰谷档。迁移 `0007` 保留历史美元记录并单独提示，不并入人民币金额。估算以供应商账单为准。

DeepSeek Live 还要求配置 `DEEPSEEK_MESSAGE_BUDGET_CNY` 和 `DEEPSEEK_ROLLING_BUDGET_CNY`。服务端按消息预留，跨批次共享滚动 30 天额度；任一预算或人民币单价缺失时不会发送云端请求。Mock 模式不需要配置。

当前 API 已接入服务端 Session 登录、HttpOnly Cookie、CSRF 校验、固定业务角色和批次级数据权限。快捷演示登录仅在 development 环境的本机回环地址启用。生产环境需要通过 `python -m app.services.accounts` 初始化首个管理员，再由管理层创建业务账号。批次隔离、库存新鲜度检查、消息/AI Run 唯一约束、人工动作幂等和审计记录已实现。真实渠道、ERP/WMS/CRM/MES、外部通知和企业单点登录尚未接入。SSE 属于按需扩展，当前使用同步 REST 和状态重读。本地 BGE 权重未配置时，知识检索回退为关键词 Mock。Vue live 请求、Trace 读取和客服确认模拟发送已验证。真实模型质量评测和供应商账单核对仍待验收。所有业务数据继续使用合成样例。
