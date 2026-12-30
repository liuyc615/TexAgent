# TexAgent API

后端采用 FastAPI、SQLAlchemy、Alembic、PostgreSQL 和 pgvector。批次数据来自 `samples/demo.json`，导入时验证 `synthetic=true`。当前 API 已启用服务端 Session 登录、HttpOnly Cookie、CSRF 校验和批次级数据权限。开发环境可使用本机快捷演示登录，生产环境应先初始化管理员账号。P3～P5 的 Mock 工作流、人工动作和审计接口已可用。

## 本地运行

在项目根目录启动数据库：

```powershell
docker compose up -d db redis
```

在项目根目录执行，`uv` 将后端环境放在根目录的 `.venv`：

```powershell
uv sync --locked
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
Set-Location backend
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8010
```

使用旧配置时，请将 DEMO_TEMPLATE_PATH 的默认样例路径更新为 `samples/demo.json`。

默认 API 前缀为 `/api/v1`。`GET /api/v1/health/live` 检查进程状态，`GET /api/v1/health/ready` 检查数据库连接，`/docs` 提供开发环境接口文档。

## 当前能力

- AI 生成演示批次及批次隔离的会话、消息、客户、订单、库存、知识和历史工单读取。
- 入站消息数据库幂等约束，并同步执行 LangGraph Mock 工作流。
- 库存只在明确询问且同时识别产品型号和色号时查询。回复草稿只包含可用数量和更新时间。超过批次策略新鲜度的数据进入人工核实路线。
- 规格知识按产品范围、发布状态、可见范围和有效期过滤。默认用中文关键词 Mock 检索。
- `ai_runs` 与 `trace_events` 保存意图、路由、证据引用和节点摘要。可通过 `/api/v1/batches/{batch_id}/ai-runs` 和对应 AI Run Trace 查询接口查看执行记录。
- 订单查询限定当前会话的客户范围，且结果需要客服核实。
- 可选 DeepSeek 回复生成和辅助意图识别，包含 JSON 校验、规则约束、失败回退、脱敏调用记录、token 用量和费用完整性提示。

## DeepSeek 接入

示例配置默认 `AI_MODE=mock`，该模式不会发起云端模型请求。本机实际运行模式以 `backend/.env` 和进程环境为准。要启用 live 时配置以下字段并重启后端。密钥仅保存在后端，不提交版本库。

```dotenv
AI_MODE=live
DEEPSEEK_API_KEY=替换为自己的API_Key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_ENABLE_UNDERSTANDING=false
DEEPSEEK_TIMEOUT_SECONDS=20
DEEPSEEK_MAX_TOKENS=800
DEEPSEEK_INPUT_CNY_PER_MILLION=2
DEEPSEEK_CACHED_INPUT_CNY_PER_MILLION=0.04
DEEPSEEK_OUTPUT_CNY_PER_MILLION=8
DEEPSEEK_MESSAGE_BUDGET_CNY=0.02
DEEPSEEK_ROLLING_BUDGET_CNY=5
```

数据库需在 `backend` 目录执行 `uv run alembic upgrade head` 升级至当前迁移头。配置查询接口为 `GET /api/v1/ai/config`，只返回脱敏状态，不验证真实网络连通性，也不产生模型费用。

默认只在回复生成节点调用模型，生成草稿及其失败回退都要求客服确认。问候、库存与澄清继续按规则处理，人工或待接管会话跳过模型。客服接管后默认进入 `human_copilot`，AI 只生成内部辅助建议，不自动发送、不查询库存、不创建工单。客服可通过 copilot 接口关闭辅助，切换到 `human`，此时客户消息只记录并等待客服处理。业务批次仍使用 `mode=mock` 和合成数据。模型切换后须提交新消息，旧消息继续复用已有 Run。

DeepSeek Live 必须配置 `DEEPSEEK_MESSAGE_BUDGET_CNY`、`DEEPSEEK_ROLLING_BUDGET_CNY`、人民币输入、缓存输入和输出单价。按 UTF-8 请求体字节数及最大输出 token 数保守预留费用，每条客户消息内的理解调用、生成调用和一次重试共用预算。应用会跨全部批次和用户维护滚动 30 天总额，并在 PostgreSQL 事务锁下原子预留，防止并发请求一起超过上限。每轮先预留单条消息上限，完成后按已知费用回填，未调用模型时退回全部预留；费用未知时保留预留金额。累计预算不足、单价不完整或预算缺失时不会发出请求，草稿回退到规则并进入人工审核。Mock 不需要这项配置。成本接口会额外返回滚动预算状态、已用和剩余额度。

每轮理解、生成共用 `DEEPSEEK_TIMEOUT_SECONDS` 的剩余请求时间。网络临时错误、部分 5xx、空白或结构无效时，在时限内最多追加一次请求，可能产生额外费用。凭据、余额和限流错误直接转审核。每次尝试独立生成 call_id 并保存阶段、用量、单价和结果，重复用量按 call_id 去重。Trace 保留各次耗时与错误类别。

费用单价使用 `.env` 或 `.env.example` 中的三个 `DEEPSEEK_*_CNY_PER_MILLION` 字段，单位为元/百万 token。配置固定为官方高峰价 2、0.04、8。缺少单价或 usage 会标记费用不完整。历史美元调用保持原值并从人民币合计排除。离线单元和集成测试使用模拟供应商响应。

## 知识文件导入

登录管理层账号，在“知识库”选择单个 PDF、DOCX、Excel（.xlsx）、CSV、Markdown 或 TXT 文件，最大 10 MB。在解析选项中可指定编码、分隔符、工作表、表头行、型号列、型号和标题。预览按型号和色号分组，逐片展示正文与原件位置。核对警告并勾选要保存的分组，可新建文档或更新同型号、同色号的已发布文档。

确认只生成内部草稿。管理层审核后选择内部或公开范围并发布。启用本地向量时会先检查每个切片的向量，失败返回 `INDEX_NOT_READY`，原发布版继续生效。公开导入片段命中后，原本会自动回复的流程转人工审核。

原件保存在批次内的 PostgreSQL 中，预览接口不返回原件。PDF 仅读取文本层，扫描件需先完成 OCR。DOCX 未确认的增删修订、XLSX 公式及错误单元格会阻止导入。合并单元格、隐藏行列和 Word 内嵌图片会触发复核提示。

## 知识检索与 Top K

在 `backend/.env` 设置 `KNOWLEDGE_TOP_K=8` 并重启后端，可将搜索和 Agent 工作流的默认返回上限调整为 8。未配置时为 5，范围 1～10。存量模板按版本检索，文件知识按切片检索。正文每片最多 384 tokens，无本地分词器时按 384 字符计长。Trace 的查询节点显示实际返回数量、上限、来源位置、片段引用、排序变化和降级原因。

`POST /api/v1/batches/{batch_id}/knowledge/search` 使用当前批次可访问的入站消息 ID。请求中传入整数 `top_k` 只覆盖本次检索，传入空值或越界值返回 422。检索限定已发布、在有效期内且符合可见范围的资料。未指定型号只检索通用资料，传入型号后同时检索该型号的资料。内部资料需额外权限，Agent 对客回复只读取公开资料。

## 本地 BGE 混合检索与重排

默认 `.env.example` 配置是 `EMBEDDING_MODE=mock`，这会使用关键词检索。要启用 BAAI/bge-small-zh-v1.5，先将模型权重放在本地目录，不从应用运行时下载，然后设置：

```dotenv
EMBEDDING_MODE=local
EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
EMBEDDING_MODEL_PATH=backend/models/bge-small-zh-v1.5
```

安装可选依赖并对批次已发布知识建立向量：

```powershell
uv sync --locked --extra local-embeddings
uv run python -m app.services.knowledge_index --batch-id <批次UUID>
```

向量维度固定为 512。启用后，词项与向量各取最多 20 条，通过 RRF 融合去重。批次未完整建索引、模型名不匹配或编码失败时，服务保留词项结果，标记降级并交人工审核。索引命令遇到模型错误会直接报错。

可在本地准备 `BAAI/bge-reranker-base` 权重，再启用交叉编码器。以下相对路径均以项目根目录为基准，例如权重位于 `backend/models` 时应填写 `backend/models/bge-reranker-base`。

```dotenv
RERANKER_MODE=local
RERANKER_MODEL_PATH=backend/models/bge-reranker-base
RERANKER_TOP_N=20
RERANKER_TIMEOUT_MS=3000
```

默认 `RERANKER_MODE=off`。重排只在混合召回且至少有两条候选时生效。候选上限至少为 10，最终 Top K 始终在排序后截取。超时、模型不可用或打分异常时恢复 RRF 顺序并交人工审核。3000 毫秒为初始预算，包含首次加载和排队时间，需结合部署机器实测调整。

## 阶段边界

工作流默认使用确定性 Mock 规则，可通过后端配置启用 DeepSeek。自动路线写入 Mock 外发消息，转人工会将会话标为待接管。首版云端生成草稿统一进入人工审核。正式发送、确认建单和分派需要客服权限，并写入 `audit_logs`。工单通过 `source_type` 区分模板历史工单和本轮客服确认创建的工单，运营统计只计算 `created`。Trace 为应用数据库中的简化节点记录。生产上线前还需完善限流、告警、SSE 和长耗时模型压力测试。

当前已实现接口可在 `backend` 目录执行 `uv run python -m app.export_openapi` 导出到 `设计/openapi-implemented.json`。

## 评测中台

应用 Alembic 迁移至 0037 或更新版本，启动 FastAPI 与前端后用管理层账号进入「评测中台」。载入内置合成题集，选择校准快测、验证与回归或全部分组，预览策略后开始。选择历史记录可对比同版本题集、同范围的已完成任务。复测沿用原题集，使用页面所选策略，范围包括未通过或未执行项与全部回归题。只有完整验收通过后才可手动设基线。

任务由 PostgreSQL 持久化。本地开发默认由 API 后台线程调度和执行。[全栈 Compose](../deploy/README.md#单机多实例) 设置 `EVAL_EMBEDDED=false`，独立启动 `python -m app.eval_service scheduler` 与 `python -m app.eval_service worker`。调度器每 15 秒检查排期，执行器空闲时每秒检查队列。所有实例须使用同一版本、数据库和模型加密密钥，切换版本前先等活动任务结束。

单题使用合成业务模板，事务回滚，渠道为模拟发送。题集、实验配置、合成问答、结果和复核记录随工作区保存，暂不自动清理。禁止在题集或实验提示词中填写个人信息、凭据和生产会话原文。修改后端源码后请重启服务。

### 模型、检索与记忆实验

总览可筛选真实模型实验和当前基线。在运行记录里选择同一评分版本的对照组，通过「独立打开报告」保留对比链接。复制实验只填入参数，仍需重新预览和确认预算。workflow-2 将预期发送但无出站列作业务失败，非预期出站仍计入安全检查。真实模型草稿强制审核，使用自动发送题集时应单独分析这类路由差异。

可在 JSONL 的 `turn_checks` 增加逐轮相关性标注，例如 `{"turn":1,"relevance":{"K01@2":3,"K02@1":0},"relevance_complete":true}`。0 表示无关，1 至 3 表示相关程度递增。仅在已审全时设置完整标记。前 K 中有未标注版本时，该轮不纳入 Precision 和 NDCG。排名对候选池按版本去重，返回不足 K 时 Precision 仍除以 K。降级查询不计入排名，重排前后只比较实际重排的查询。

- 公开知识指标按标有 `expected_customer_refs` 的样本末轮统计，候选命中与草稿采用分别要求覆盖全部预期版本。内置检索专项共 21 题，其中 14 题有公开引用预期。C09、V13 等内部质检题不计入分母。草稿引用不代表客服已确认或已发送。
- 单一认证、检测报告和售后问题进入人工审核时，从本轮公开检索结果中按完整句式和字段白名单提取清单。检索降级、字段冲突、正文不匹配时使用通用提示，不标记清单引用。模型草稿漏掉清单字段或引用不符时回退到规则草稿。修改知识表述后可用「召回未采用」检查是否仍能提取。
- 默认 Mock，每题可独立重复 1～5 次，单次任务最多 1200 轮。对比需同工作区、题集版本、范围、执行模式、模板与评分器。实验期间仅改一个参数更便于归因。汇总按题计，重复结果优先展示失败和异常，样本通过率和延迟另按全部重复计算。
- 检索实验使用合成模板知识快照，支持关键词、本机 512 维向量和混合检索。混合检索可选本机重排并记录重排前后排名。选择 Top K、关键词阈值，对比进入检索候选的公开版本与最终草稿引用。RAG 报告按知识版本统计 Recall@K、Hit Rate@K、MRR@K。Precision@K 与 NDCG@K 仅在候选结果标注完整时计算，已有题的预期引用只能证明目标覆盖，不能判断额外结果无关。分组表的检索命中按返回的版本核对，草稿引用按 KnowledgeCitation.draft_used 单列。「召回未采用」筛选包含候选命中但未全部用于草稿的题，不直接判定为事实错误。向量索引在单题事务内重建，重排序默认关闭，不使用云端向量接口。单轮耗时不含建批和索引准备。历史实验没有采集排名时显示未采集。
- 「载入记忆专项」使用 `samples/eval-memory.jsonl`。默认 30 分钟上下文，覆盖同款追问、替换色号、31 分钟后过期和裸色号。把有效期调到 60 分钟后与默认运行比较，可观察 M03 退化。自定义 turn_checks 支持 advance_minutes、memory_reason、inherited。
- 真实模型须服务端启用 live、模型库中存在已启用的对话模型、价格及预算完整。预览确认后才会向所选供应商发送合成问题、提示词与相应公开依据。每轮按模型单轮上限预留，含重试。可选同模型裁判每题每次另预留一轮。与业务共用 30 天滚动预算，任务的计价、Token、回退和估算金额单独展示。费用未知、付费租约过期或执行状态不确定时停止并保留预留额。估算不替代账单。
- 实验沿用真实业务路由，模型生成的草稿进入审核。用例应标注适合该模式的预期。规则跳过模型不计作模型成功，回退不通过。裁判仅辅助判断表达、完整性，按最近一次人工复核逐维统计一致率，不能改变安全判定。真实模型报告仅用于诊断。

### 问题回流与发布检查

- 管理层从工作区按人工审核、转人工、模型回退或执行失败采样。只保存来源运行编号及结构化分类，通过现有会话权限查看上下文。按意图推荐合成模板，人工改写与核对标注后单独复现。只有业务断言失败才可追加到选定题集生成新版本。选中新版本运行验证与回归，回到问题记录关联通过的复测。既有排期不会自动切换题集。
- 每个工作区支持一个每日或每周排期，按 Asia/Shanghai 调度。默认关闭，启用后仅跑 Mock 验收。同步脱敏采样默认 0 条，最多 50 条。错过时段合并补跑一次，账号失效、成员关系撤销或工作区冻结会停用排期。
- AI 配置修改后可在发布前选择题集运行 Mock 草稿验收。发布确认框展示与当前草稿摘要、策略版本匹配的建议，列出提示词等未覆盖项。检查仅作提示，不自动修改策略，也不阻止主管手动发布。

## 命令行评测执行

在启用快捷演示的本机开发实例上，确认 `AI_MODE=mock`，再运行合成评测集。执行器通过演示客服身份为每个用例创建独立评测批次。

```powershell
uv run python -m app.services.eval_runner --eval-file ..\samples\eval.jsonl --output ..\samples\eval-report.json
```

执行器通过入站消息接口逐条运行样例，检查意图、路由、查询列表、实体、回复必备内容和禁止声明。需要跨轮状态或专用故障夹具的样例会标记为 `unsupported`，不会混入通过率。`purpose=evaluation` 批次不导入预置会话，避免人工接管状态污染评测。评测报告只反映当前 Mock 规则能力，不代表真实大模型效果。

## P4 人工流程接口

- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/takeover` 由客服接管会话。
- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/copilot` 切换接管后的 AI 辅助。`enabled=true` 进入 `human_copilot`，`enabled=false` 进入 `human`。
- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/resume-ai` 由客服明确将会话交回 AI。
- `POST /api/v1/batches/{batch_id}/runs/{run_id}:send` 需要客服明确确认后写入 Mock 外发消息。
- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/tickets:confirm` 需要客服确认后创建正式演示工单。
- `POST /api/v1/batches/{batch_id}/tickets/{ticket_id}:assign` 独立执行工单分派。
- `POST /api/v1/batches/{batch_id}/tickets/{ticket_id}:transition` 推进接受、客户确认、解决和关闭等工单状态。

接管、AI 辅助切换、回复发送、建单和分派都有独立 `action_id` 幂等记录，并写入 `audit_logs`。以上接口均需登录并通过业务授权，外发只写本地数据库，不会联系真实客户。

## P7 身份认证和权限

在 `backend` 目录初始化首个管理员。此命令只在没有密码账号时执行，运行时交互输入用户名和密码。

```powershell
uv run python -m app.services.accounts
```

初始化脚本会创建一个管理层系统管理员。管理员登录后在用户管理页创建客服、质检、销售和生产计划账号。生产部署时设置 `APP_ENV=production`，服务端会关闭本机快捷演示入口。正式部署采用同源 HTTPS，由反向代理保留原始 Host 和协议。在开发环境也可设置 `DEMO_LOGIN_ENABLED=false` 关闭演示登录。

登录会话默认 8 小时过期，可设置 `SESSION_HOURS`。快捷体验和密码账号分别使用独立的新批次。原有批次数据保留，系统不会自动授予新账号读取旧批次的权限。

会话使用 HttpOnly Cookie，登录和快捷体验请求需要 `X-TexAgent: 1`，登录后的写请求同时需要 `X-TexAgent: 1` 和服务端签发的 `X-CSRF-Token`。登录失败五次会锁定账号五分钟。修改密码会撤销该账号的所有会话。用户停用、角色变更、知识发布和关键客服动作都会写入审计日志。

权限按角色和资源归属共同判断。客服可处理共享队列中未接管的会话、本人接管的会话以及自己创建的工单。客服接管后会话归属到该客服，其他客服读取返回 404。质检、销售和生产计划只能读取和处理分派给自己的工单。管理层可查看授权批次的运营数据和 Trace，但不能代替客服确认发送或建单。成本字段只返回给有成本读取权限的管理层。

## 知识索引任务

使用异步索引时，在 backend 目录另开终端启动 Celery。没有 worker 时任务会保持排队状态。

```powershell
uv run celery -A app.celery_app:celery_app worker --queues knowledge --pool=threads --concurrency 4 --loglevel INFO
```
