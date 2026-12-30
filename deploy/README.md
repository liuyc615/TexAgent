# TexAgent 单机 Docker 部署

本目录使用独立 Compose 项目 texagent-stack 和独立数据卷。根目录 compose.yaml 仅用于原开发环境。需要 Linux 容器、Docker Compose v2.20+，首次构建需能访问 Docker Hub、PyPI、npm 和 Alpine 软件源。所有命令从本目录执行。

## 首次启动

使用 Python 3 执行 `python init_env.py`，也可以只用 Docker。以下命令适用于 PowerShell 和 Bash，已有 .env 时会保留原文件。

```sh
docker run --rm -v "${PWD}:/config" python:3.12-slim python /config/init_env.py
docker compose config -q
docker compose up -d --build --wait --wait-timeout 180
docker compose ps -a
docker compose exec api python -m app.services.accounts
```

最后一条只在首次创建管理员时交互执行。设置用户名和至少 12 位密码，打开 [本机工作台](https://127.0.0.1:8443/)。首次使用自签名证书会看到信任提示。管理员仍使用现有合成样例，快捷登录关闭，默认 Mock，不接入真实业务。模型库与后端开发用 .env 相互独立，未打包可选本地模型。

请单独安全保管 deploy/.env，其中含数据库口令和模型加密密钥。数据库口令仅在空卷首次初始化时设置，已有数据时不要重新生成文件。不要分享展开后的 Compose 配置。

## 验证

migrate 以 0 退出，其他五个服务均应 healthy。API、Worker 和迁移共用 migrate 构建的后端镜像。API 使用单进程，知识 Worker 监听 knowledge 队列。只有 web 发布端口。

```sh
docker compose exec api alembic current
docker compose exec worker celery -A app.celery_app:celery_app inspect active_queues
docker compose logs --tail 50 migrate api worker web
```

在 PowerShell 执行 `Get-Content -Raw smoke.py | docker compose exec -T api python -`，Bash 执行 `docker compose exec -T api python - < smoke.py`。脚本从内部网络检查前端资源、数据库就绪、同源请求与快捷登录禁用状态，跳过本地证书验证。宿主机另用浏览器检查实际入口。

## 配置与维护

- 默认仅绑定 127.0.0.1。企业内网部署前，使用 Compose 覆盖文件将 web 的证书卷改为只读挂载 `/受控证书目录:/etc/texagent/tls:ro`，其中放置匹配域名的 fullchain.pem 和 privkey.pem，再调整 BIND_ADDRESS 和 HTTPS_PORT。更新证书后重启 web。
- 如与现有网络重叠，同时调整 PROXY_SUBNET、PROXY_IP 和 API_IP，两个地址须不同且在同一子网内。API 仅信任 Nginx 的转发头。
- 发布前备份数据库和配置，暂停新评测并等待旧任务完成。确认完整的 backend/app/agent 目录已纳入发布版本。修改 IMAGE_TAG 后执行上述构建启动命令，复查迁移和冒烟结果。升级有不兼容迁移时先停应用，不能只回退镜像。
- `docker compose down` 停止并保留卷。重新启动使用 `docker compose up -d --wait`。不要使用 down -v，它会删除本项目数据库、Redis 和本地证书卷。
