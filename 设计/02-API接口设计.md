# API 接口设计

## 1. API 范围

当前已落地批次、会话、消息、库存按需查询、知识检索、AI Run、Trace、人工接管、确认发送、确认建单、工单分派、运营概览、趋势、成本估算和审计查询接口。DeepSeek 接入代码已实现，默认 Mock，真实云端质量尚未验收。SSE、生产级登录鉴权和外部系统接入仍属于后续生产化工作。入站消息同步触发工作流，库存仅在识别到明确库存意图时查询。

本文件和 `openapi.json` 描述目标设计，部分接口与校验尚未实现。当前路由和请求结构以 `openapi-implemented.json` 为准，可在 `backend` 目录执行 `python -m app.export_openapi` 更新。`GET /ai/config`、模型调用元数据、费用完整性和指定会话的接入说明见 [DeepSeek 接入与验收](12-DeepSeek接入与验收.md)。

API 面向 Vue 3 工作台和演示脚本，后端采用 Python、FastAPI 和 Pydantic。接口以 REST 为主，长耗时状态使用 SSE 推送。默认请求都运行在一个 `batch_id` 下，业务数据只来自该批次的 Mock 数据。

默认前缀为 `/api/v1`。所有时间使用 ISO 8601，服务端保存为 `timestamptz`。请求头建议包含 `X-Request-Id`，会创建资源、发送消息或推进状态的写操作必须包含 `Idempotency-Key`。纯读取型知识检索不需要幂等键。接口返回 `trace_id` 或 `request_id`，便于从页面下钻到 Trace 和审计。

除特别说明外，分页参数为 `page`、`page_size`，`page_size` 最大 100。错误响应统一采用下面的结构。

后端基础阶段还提供 `GET /health/live` 和 `GET /health/ready`。前者检查进程存活，后者检查数据库连接，数据库不可用时返回 503。健康检查不要求登录。

```json
{
  "error": {
    "code": "VERSION_CONFLICT",
    "message": "草稿已被更新，请刷新后重试",
    "details": {"current_version": 3},
    "request_id": "req_01"
  }
}
```

## 2. 鉴权、批次和权限

首版可使用演示登录返回的固定用户，生产接口应使用 OIDC/JWT。后端从令牌取得 `user_id` 和 `role`，不信任请求体中的操作者字段。

- 含 `{batch_id}` 的资源路径指定当前批次。客户端可额外发送 `X-Demo-Batch-Id` 作为工作台上下文，若同时提供且与路径不一致，服务器返回 `400 BATCH_CONTEXT_MISMATCH`。服务器必须校验批次状态和当前用户权限。
- `mock` 和 `live` 由批次配置决定。客户端不能通过单次请求绕过模式开关。
- `agent` 可处理授权队列并确认发送、建单和分派。
- `manager` 可查看授权范围内的成本、配置和聚合数据，但不能代替客服确认。
- `quality`、`sales`、`planner` 只能访问分派给自己的工单和必要上下文。

## 3. 资源接口

### 3.1 批次和当前用户

| 方法和路径 | 用途 | 关键请求参数 | 返回 |
| --- | --- | --- | --- |
| `GET /demo-batches/current` | 获取当前演示批次、模式和模拟时钟 | 无 | `batch_id`、`template_id`、`mode`、`purpose`、`initial_time`、`clock_now`、`synthetic` |
| `POST /demo-batches` | 从模板创建新的隔离批次 | `template_id`、`mode`、`purpose` | 新批次摘要。旧批次不修改。`purpose` 为 `demo`、`evaluation` 或 `preview` |
| `POST /demo-batches/{batch_id}/freeze` | 冻结演示批次 | 无 | 批次状态 |
| `GET /me` | 当前用户和角色 | 无 | `user_id`、`role`、可见范围 |

### 3.2 会话和消息

#### 接收入站消息

`POST /batches/{batch_id}/messages:ingest`

```json
{
  "channel": "wecom",
  "channel_account": "WC-DEMO",
  "external_contact_id": "wecom-C01",
  "source_message_id": "EXT-100",
  "received_at": "2026-12-24T10:00:00+08:00",
  "content": "JX-220，色号 19-4024，还有多少现货？",
  "attachments": []
}
```

新消息返回 `201`，重复消息返回 `200`，响应结构如下。

```json
{
  "batch_id": "B01",
  "conversation_id": "V02",
  "message_id": "M02",
  "duplicate": false,
  "ai_run": {
    "run_id": "R-M02-01",
    "state": "running",
    "route": null,
    "trace_id": "TR-M02-01"
  }
}
```

重复的渠道回调只返回已有消息和 AI 运行，不重新调用模型或库存接口。

#### 查询会话队列和详情

- `GET /batches/{batch_id}/conversations?status=pending_agent&owner_mode=pending_takeover`
- `GET /batches/{batch_id}/conversations/{conversation_id}`
- `GET /batches/{batch_id}/conversations/{conversation_id}/messages`
- `GET /batches/{batch_id}/conversations/{conversation_id}/context`

详情响应包含客户摘要、授权订单、当前控制权、最新 AI 运行、回复草稿、工单草稿和必要的 Trace 摘要。客服没有权限的订单字段返回 403 或脱敏后的状态，不返回“其他客户是否存在该订单”。

#### SSE 状态流

`GET /batches/{batch_id}/conversations/{conversation_id}/events`

事件类型包括 `message_received`、`ai_progress`、`draft_updated`、`handoff_required`、`outbound_status`、`ticket_created` 和 `error`。SSE 断线后客户端使用 `Last-Event-ID` 重放，不能重复执行业务动作。

### 3.3 AI 处理和 Trace

- `POST /batches/{batch_id}/messages/{message_id}/runs` 用于对失败或失效运行发起一次显式重试。最多按策略重试一次，不自动切换模型。
- `GET /batches/{batch_id}/runs/{run_id}` 用于查看意图、实体、路由、查询计划、证据和状态。
- `GET /batches/{batch_id}/traces/{trace_id}` 用于查看按序号排列的 Trace 事件。客户原文按权限返回引用或脱敏内容。
- `GET /batches/{batch_id}/traces?conversation_id=&status=` 用于查询 Trace 列表。

下面是 Trace 事件响应示例。

```json
{
  "trace_id": "TR-M02-01",
  "thread_id": "B01:V02:M02",
  "state": "succeeded",
  "events": [
    {"sequence_no": 1, "node": "ingest", "status": "succeeded"},
    {"sequence_no": 2, "node": "understand", "status": "succeeded", "output": {"intent": "stock"}},
    {"sequence_no": 3, "node": "stock_query", "status": "succeeded", "output": {"available_quantity": 860, "updated_at": "2026-12-24T09:58:00+08:00"}},
    {"sequence_no": 4, "node": "compose", "status": "succeeded"},
    {"sequence_no": 5, "node": "auto_send", "status": "succeeded"}
  ]
}
```

### 3.4 库存查询

`GET /batches/{batch_id}/inventory/available`

查询条件至少提供 `product_id` 或 `color_code`，最多返回唯一匹配的可用库存。没有唯一匹配时返回澄清需要的候选摘要，不返回数量。

唯一查询的请求参数示例为 `?product_id=JX-220&color_code=19-4024&message_id=M02`。

唯一匹配时响应如下。

```json
{
  "available_quantity": 860,
  "updated_at": "2026-12-24T09:58:00+08:00"
}
```

成功响应严格只有 `available_quantity` 和 `updated_at`。界面按固定单位米显示数量，`available_quantity=0` 是有效成功结果。Trace 通过会话消息和单独的 Trace 接口查看，不混入库存结果。

错误情况按下表区分。

| HTTP | `error.code` | 处理 |
| --- | --- | --- |
| 400 | `INVENTORY_QUERY_INCOMPLETE` | 条件不足，进入澄清 |
| 409 | `INVENTORY_AMBIGUOUS` | 色号或面料对应多个记录，返回候选名称供澄清 |
| 404 | `INVENTORY_NOT_FOUND` | 没有匹配记录，不转成零库存 |
| 409 | `INVENTORY_STALE` | 更新时间超过批次 `stock_max_age_minutes` |
| 504 | `INVENTORY_TIMEOUT` | Mock 或外部接口超时 |
| 403 | `SCOPE_DENIED` | 当前身份不能查询关联数据 |

这条接口只在 AI 路由确认客户明确询问库存后调用。客服可以核对查询条件和结果，不能因为库存信息可能有用就后台预查。每次库存读取都关联对应客户消息并记录 Trace。

### 3.5 知识检索

`POST /batches/{batch_id}/knowledge/search`

```json
{
  "query": "JX-220 的成分和克重",
  "scope": "public",
  "product_id": "JX-220",
  "top_k": 5,
  "message_id": "M01"
}
```

返回文档 ID、版本、片段、相关性分数和是否可用于回复。只有 `published` 且在有效期内的版本可标记为 `usable=true`。内部文档需有对应角色权限。

`GET /batches/{batch_id}/knowledge/documents` 和 `GET /batches/{batch_id}/knowledge/documents/{document_id}/versions` 用于知识库页面。发布、停用和版本变更是管理层操作，必须写审计。

### 3.6 回复草稿、接管和发送

#### 接管会话

`POST /batches/{batch_id}/conversations/{conversation_id}/takeover`

请求体为 `{"expected_version": 4, "reason": "quality_review"}`。成功后设置 `owner_mode=human`、`status=agent_processing` 和负责人。抢占失败返回 `409 TAKEOVER_CONFLICT`，不覆盖现有负责人。

#### 编辑草稿

`POST /batches/{batch_id}/reply-drafts/{draft_id}/versions`

请求体为 `{"base_version": 1, "body": "...", "evidence_refs": ["K07@3"]}`。保存不发送。当前消息版本变化时返回 `409 STALE_DRAFT`。

#### 确认发送

`POST /batches/{batch_id}/reply-drafts/{draft_id}:send`

请求体示例如下。

```json
{
  "draft_version": 2,
  "conversation_version": 7,
  "action_id": "A-01",
  "confirm": true
}
```

后端再次核对权限、当前版本、证据有效性、自动回复开关和必要的人工确认。成功返回 `202` 和 `outbound_message_id`。重复 `action_id` 返回原结果。渠道回执未知时返回 `outbound_status=unknown`，禁止客户端自动重发。

### 3.7 工单

- `GET /batches/{batch_id}/tickets` 按状态、优先级、负责人和截止时间筛选。
- `GET /batches/{batch_id}/tickets/{ticket_id}` 返回工单、来源会话、必要订单和事件。
- `POST /batches/{batch_id}/ticket-drafts` 从当前会话生成或保存工单草稿，只保存草稿。
- `POST /batches/{batch_id}/ticket-drafts/{draft_id}/versions` 编辑草稿。
- `POST /batches/{batch_id}/ticket-drafts/{draft_id}:confirm` 由客服确认建单。
- `POST /batches/{batch_id}/tickets/{ticket_id}:assign` 将工单分派给质量、销售或生产计划人员。
- `POST /batches/{batch_id}/tickets/{ticket_id}:transition` 用于接受、备注、请求客户确认、退回、解决或关闭。

确认建单请求示例如下。

```json
{
  "draft_version": 1,
  "action_id": "A-02",
  "confirm": true
}
```

成功响应如下。

```json
{
  "ticket_id": "TK-10285",
  "status": "pending",
  "sla_due_at": "2026-12-24T14:02:00+08:00",
  "created_action_id": "A-02",
  "duplicate": false
}
```

工单确认不自动发送客户消息，也不自动分派。分派和客户回复是独立动作。

### 3.8 分析、成本和审计

- `GET /batches/{batch_id}/analytics/overview?from=&to=` 返回会话量、自动回复率、人工接管率、工单数量和成本估算。
- `GET /batches/{batch_id}/analytics/trends?metric=&granularity=day` 返回趋势数据。
- `GET /batches/{batch_id}/analytics/drilldown?metric=&value=` 下钻到会话或工单。
- `GET /batches/{batch_id}/costs?from=&to=` 仅管理层可用，返回估算费用、已计费费用和待对账费用。
- `GET /batches/{batch_id}/audit-logs?resource_type=&resource_id=` 按权限查询操作记录。
- `GET /batches/{batch_id}/notifications` 查询未读 SLA 提醒。
- `POST /batches/{batch_id}/notifications/{notification_id}:ack` 确认提醒，不改变工单状态。

概览响应示例如下。

```json
{
  "batch_id": "B01",
  "window": {"from": "2026-12-24T10:00:00+08:00", "to": "2026-12-24T10:05:00+08:00"},
  "metrics": {
    "conversation_count": 3,
    "auto_reply_rate": 0.667,
    "human_takeover_rate": 0.333,
    "tickets_created": 1,
    "estimated_cost_usd": 0.0045
  },
  "calculated_at": "2026-12-24T10:05:00+08:00",
  "excluded": ["preview", "evaluation", "other_batches"]
}
```

## 4. 状态码和冲突处理

| 状态码 | 适用情况 |
| --- | --- |
| 200 | 查询成功、幂等重复请求返回原结果 |
| 201 | 新建资源成功 |
| 202 | 已接受异步处理或等待渠道回执 |
| 400 | 请求字段或业务条件不完整 |
| 400 | `X-Demo-Batch-Id` 与资源路径中的 `batch_id` 不一致 |
| 401 | 未登录或令牌无效 |
| 403 | 无权访问资源 |
| 404 | 资源不存在或对当前用户不可见 |
| 409 | 版本冲突、状态冲突、查询歧义或库存过期 |
| 422 | Pydantic schema 校验失败 |
| 429 | 频率或预算限制 |
| 500 | 未分类服务错误，返回 request_id |
| 504 | 外部业务接口超时 |

## 5. API 行为验收

- 重放同一 `source_message_id` 不得产生第二次 AI 调用。
- 重复 `action_id` 不得重复发送、建单或推进工单。
- 旧 `draft_version` 或 `conversation_version` 必须返回 409，不能覆盖新版本。
- 未明确库存诉求的消息不得出现库存接口调用。
- 库存查询成功只返回可用数量和更新时间。零值、过期、未找到、超时必须区分。
- 客服确认建单前只存在草稿，确认后才生成工单和 SLA 起点。
- 评测和预览使用 `purpose=evaluation` 或 `purpose=preview` 的独立批次，不能进入演示运营统计。只有 `purpose=demo` 的批次参与运营概览。
