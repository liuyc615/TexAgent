# TexAgent API

后端采用 FastAPI、SQLAlchemy、Alembic、PostgreSQL 和 pgvector。批次数据来自 `设计/样例/demo.json`，导入时验证 `synthetic=true`。当前 API 未启用登录鉴权，仅用于本地演示。P3～P5 的 Mock 工作流、人工动作和审计接口已可用。

## 本地运行

在项目根目录启动数据库：

```powershell
docker compose up -d db
```

在 `backend` 目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
Copy-Item .env.example .env
alembic upgrade head
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8010
```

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

默认 `AI_MODE=mock`，不会发起云端模型请求。要启用时，在已有 `.env` 中补充以下字段并重启后端。密钥仅保存在后端，不提交版本库。

```dotenv
AI_MODE=live
DEEPSEEK_API_KEY=替换为自己的API_Key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_ENABLE_UNDERSTANDING=false
```

数据库需执行 `python -m alembic upgrade head` 升级至 `20261224_0006`。配置查询接口为 `GET /api/v1/ai/config`，只返回脱敏状态，不验证真实网络连通性，也不产生模型费用。

默认只在回复生成节点调用模型，生成草稿及其失败回退都要求客服确认。问候、库存与澄清继续按规则处理，人工或待接管会话跳过模型。业务批次仍使用 `mode=mock` 和合成数据。模型切换后须提交新消息，旧消息继续复用已有 Run。

费用单价使用 `.env.example` 中的三个可选 `DEEPSEEK_*_COST_PER_MILLION` 字段，单位为美元/百万 token。缺少单价或 usage 会标记费用不完整。本轮未使用真实 Key，全部模型测试使用模拟响应。

详细流程、错误码、费用计算、限制与验收方式见 [DeepSeek 接入与验收](../设计/12-DeepSeek接入与验收.md)。

## 本地 BGE 向量检索

默认 `.env.example` 配置是 `EMBEDDING_MODE=mock`，这会使用关键词检索。要启用 BAAI/bge-small-zh-v1.5，先将模型权重放在本地目录，不从应用运行时下载，然后设置：

```dotenv
EMBEDDING_MODE=local
EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
EMBEDDING_MODEL_PATH=models/bge-small-zh-v1.5
```

安装可选依赖并对批次已发布知识建立向量：

```powershell
python -m pip install -e ".[local-embeddings]"
python -m app.services.knowledge_index --batch-id <批次UUID>
```

路径无效、依赖缺失或模型加载/编码失败时，在线知识查询会回退至关键词检索并记录警告。索引命令则会报错，避免误报建索引成功。向量维度固定为 512。当前模型权重未配置，因此真实 BGE 向量路径尚未完成实测。

## 阶段边界

工作流默认使用确定性 Mock 规则，可通过后端配置启用 DeepSeek。自动路线写入 Mock 外发消息，转人工会将会话标为待接管。首版云端生成草稿统一进入人工审核。正式发送、确认建单和分派需要客服权限，并写入 `audit_logs`。工单通过 `source_type` 区分模板历史工单和本轮客服确认创建的工单，运营统计只计算 `created`。Trace 为应用数据库中的简化节点记录。生产上线前还需鉴权、限流、告警、SSE 和长耗时模型压力测试。

当前已实现接口可执行 `python -m app.export_openapi` 导出到 `设计/openapi-implemented.json`。原 `设计/openapi.json` 保留为目标设计。

## 评测执行

API 启动后，可通过以下命令运行合成评测集：

```powershell
python -m app.services.eval_runner --eval-file ..\设计\样例\eval.jsonl --output ..\设计\样例\eval-report.json
```

执行器通过入站消息接口逐条运行样例，检查意图、路由、查询列表、实体、回复必备内容和禁止声明。需要跨轮状态或专用故障夹具的样例会标记为 `unsupported`，不会混入通过率。`purpose=evaluation` 批次不导入预置会话，避免人工接管状态污染评测。最新结果为 39 条可执行样例通过 35 条，基础夹具通过率 89.74%。评测报告只反映当前 Mock 规则能力，不代表真实大模型效果。

## P4 人工流程接口

- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/takeover` 由客服接管会话。
- `POST /api/v1/batches/{batch_id}/runs/{run_id}:send` 需要客服明确确认后写入 Mock 外发消息。
- `POST /api/v1/batches/{batch_id}/conversations/{conversation_id}/tickets:confirm` 需要客服确认后创建正式演示工单。
- `POST /api/v1/batches/{batch_id}/tickets/{ticket_id}:assign` 独立执行工单分派。

接管、回复发送、建单和分派都有独立 `action_id` 幂等记录，并写入 `audit_logs`。以上接口仍无登录鉴权，外发只写本地数据库，不会联系真实客户。详细验收见 `设计/10-P4人工流程与工单.md`。
