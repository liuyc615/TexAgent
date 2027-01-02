# TexAgent 单机 Docker 部署

准备好 Docker（Linux 容器）和 Compose v2.20+，下载完整仓库，在 **`deploy/` 目录**执行下面的命令。首次安装需要联网构建镜像。根目录的 Compose 只启动开发用数据库和 Redis。

## 首次安装

```sh
docker run --rm -v "${PWD}:/config" python:3.12-slim python /config/init_env.py
docker compose up -d --build --wait --wait-timeout 180
docker compose exec api python -m app.services.accounts
```

1. 第一条生成本机配置，已有 `.env` 会保留。如果原部署的配置丢失，先从备份找回。
2. 第二条构建镜像，自动迁移数据库并等待服务就绪。
3. 最后一条交互创建首个管理员，密码至少 12 位。已有管理员时跳过。

API 镜像内置 BGE-small-zh-v1.5 的 ONNX 向量模型和 tokenizer 必要文件。构建时会实际生成 512 维向量，并检查镜像未安装 PyTorch。模型不需要启动时联网下载，也不需要额外挂载。重排模型默认关闭，镜像不包含重排权重。

打开 [本机工作台](https://127.0.0.1:8443/)，用刚创建的账户登录。默认使用本机自签名证书，浏览器会提示证书不受信任。当前工作区含合成数据，模型默认 Mock，快捷登录已关闭。

> 当前版本从源码构建。预构建镜像安装包、`texagentctl` 和浏览器首次初始化仍在规划中。

### 招聘演示

仅在专用合成数据环境设置 `deploy/.env` 的 `RECRUITER_DEMO_ENABLED=true`，首次使用新版需按上文重新构建。此后调整开关执行 `docker compose up -d --wait --no-deps api`。使用 HTTPS 打开登录页，点击登录即可进入客服工作台，无需创建管理员。表单预填值仅用于选择演示入口，不是管理员凭据。

默认关闭。启用后，登录页保留客服预填并开放客服、管理层、技术和质检、销售、生产计划五个快捷入口。管理层能查看配置和评测，不能修改配置、发起付费测试、管理账号、重开批次或发布知识。所有访客共享演示工作区，业务操作会保存，请勿录入真实资料。关闭开关并更新 API 后，演示会话不再可用。本机回环地址无法直接分享给远程访客。

## 日常使用

| 操作 | 在 `deploy/` 执行 |
|---|---|
| 停止并保留数据 | `docker compose down` |
| 再次启动 | `docker compose up -d --wait` |
| 查看状态 | `docker compose ps -a` |
| 排查启动失败 | `docker compose logs --tail 50 migrate api worker web` |

默认启动七个常驻容器，分别为 Web、API、数据库、Redis、知识 Worker、评测 Worker 和评测调度器。正常情况下，`migrate` 完成后显示 `Exited (0)`，常驻容器显示 `healthy`。

## 单机多实例

默认每种服务各一份。需要增加并发时，在 `deploy/.env` 添加或修改以下配置。旧版升级请先读下一段。

```dotenv
API_REPLICAS=3
KNOWLEDGE_WORKER_REPLICAS=2
EVAL_WORKER_REPLICAS=1
```

**首次从固定 IP 版本升级**时，备份并保留原 `.env`、项目名和数据卷。暂停评测排期并等待活动任务结束，在维护窗口执行 `docker compose down` 重建网络，再执行首次安装的第二条命令。旧 `API_IP` 已忽略，自定义网段需按下文调整。验证登录和评测后恢复排期。

之后调整数量只需运行 `docker compose up -d --wait --no-deps api worker eval-worker`，再用 `docker compose ps` 确认副本健康。Nginx 通过 Docker DNS 更新地址，切换时可能短暂出现请求失败。新容器就绪后可用 `docker compose logs --tail 30 api` 确认各副本收到请求。

- API 每容器一个进程。知识 Worker 处理知识索引。评测 Worker 从 PostgreSQL 领取任务，调度器独立运行一份。单个工作区仍限制一个活动评测，多 Worker 主要服务多个工作区。
- 按每 API 最多 `API_DB_POOL_SIZE + API_DB_MAX_OVERFLOW`（默认 5 + 10）条连接、每个后台进程最多 5 条估算。上述配置上限约 65 条，另给迁移、管理和其他应用留余量。增加副本前核对 PostgreSQL 连接上限和内存。
- 这是单机扩容。数据库、Redis、Web 和宿主机仍有单点故障风险。

## 数据与备份

| 位置 | 内容 |
|---|---|
| `texagent-stack_postgres` | 账号、会话、知识、附件、向量和评测记录 |
| `texagent-stack_redis` | Celery 队列与任务结果 |
| `texagent-stack_tls` | 本机证书与私钥 |
| `deploy/.env` | 数据库口令、模型加密密钥及部署配置 |

前三项是 Docker 命名卷。重建容器时沿用原项目名和卷即可保留数据。**请勿执行 `docker compose down -v`，它会删除这些卷。**

### 手动备份数据库

以下命令适用于 PowerShell 和 Bash。先确认目标文件名未使用，每次备份更换日期或序号。逐条执行，任一步失败就停止。

```sh
docker compose exec -T db pg_dump -U agent -d textile_agent -Fc -f /tmp/texagent.dump
docker compose exec -T db pg_restore --list /tmp/texagent.dump
docker compose cp db:/tmp/texagent.dump "${HOME}/texagent-001.dump"
docker compose exec -T db rm /tmp/texagent.dump
```

导出文件保存在当前用户的主目录。请加密后复制到另一台机器，另行加密保管原 `.env`，否则恢复后可能无法解密模型凭据。目录清单可读仅说明归档头能解析，仍需在独立的 PostgreSQL 16 + pgvector 环境试恢复并抽查附件、知识和账号。当前没有自动备份计划。

<details>
<summary>进阶设置与发布检查</summary>

- 默认只开放本机 8443。端口冲突时修改 `.env` 的 `HTTPS_PORT` 并执行 `docker compose up -d --wait`。内网开放前为 web 挂载匹配域名的可信证书目录到 `/etc/texagent/tls`，其中包含 `fullchain.pem` 和 `privkey.pem`，再调整 `BIND_ADDRESS`。
- 网段冲突时一起调整 `PROXY_SUBNET`、`PROXY_IP` 和 `API_IP_RANGE`。例如使用 `172.29.230.0/28`、`172.29.230.2`、`172.29.230.8/29`。代理地址和动态分配范围均在子网内，代理地址应在动态范围之外。确保可用地址足够，API 只信任 Nginx 的地址。
- 首次构建需要 Docker Hub、PyPI、npm 和 Alpine 软件源。API、Worker 和迁移共用同一镜像，其中包含默认向量 ONNX 模型，但不包含重排模型或重复的 safetensors 权重。
- 验证代理和数据库时，PowerShell 使用 `Get-Content -Raw smoke.py | docker compose exec -T api python -`，Bash 使用 `docker compose exec -T api python - < smoke.py`。脚本只检查内部访问，仍需浏览器验证宿主机入口。
- 升级前暂停排期、等评测任务结束，备份数据库和配置，保留旧版本。切换到目标源码，设置新的 `IMAGE_TAG`，重新执行首次安装的第二条命令。检查 `docker compose exec api alembic current` 与 `docker compose exec api alembic heads` 一致，确认登录和知识索引正常后再恢复排期。涉及不兼容迁移时提前停写并制定数据库恢复方案。

</details>
