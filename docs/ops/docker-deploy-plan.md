# Docker 部署方案（待评审，未执行）

> 目标：把 `ai-service-agent` Runtime 做成可重复构建的容器，按 L0→L3 分阶段上线。
> 本文只描述方案与文件内容，**尚未创建 Dockerfile / compose，也未执行任何构建或启动**。

## 1. 运行形态（读代码得出的事实）

| 项 | 事实 | 依据 |
|---|---|---|
| 进程模型 | 单进程 uvicorn，`0.0.0.0:8000` | `src/ai_service_agent/main.py` |
| 入口 | `ai-service-agent`（project.scripts） | `pyproject.toml` |
| Python | `>=3.14`，依赖由 `uv.lock` 锁定 | `pyproject.toml` / `.python-version` |
| 持久化 | 两个 SQLite 文件：`data/ai_service.db`（会话、checkpoint、审批、handoff、users）、`data/mock_ecommerce.db`（订单域） | `config.py` 的 `db_path` / `mock_ecommerce_db_path`，路径均相对 CWD |
| 静态资源 | `web/` 目录同源挂在 `/`（API 路由已先注册） | `harness/server.py` 的 `_web_dir = parents[3]/"web"` |
| 外部依赖（必需） | OpenAI 兼容 LLM（`LLM_*` / `ROUTER_*` / `ARK_*`） | `config.py` |
| 外部依赖（可选） | Chatwoot（`CHATWOOT_*`）、LightRAG（`LIGHTRAG_BASE_URL`，不可达时 `kb_search` 降级为「检索结果：不可用」）、LangSmith（`LANGSMITH_*`） | `tools/kb.py`、`harness/chatwoot.py` |
| 健康检查 | **没有 `/health` / `/ready`**；最接近的是公开的 `GET /config` | `server.py` |

### 两条硬约束（决定容器拓扑）

1. **只能单副本、单 worker。** checkpointer 是进程内 SQLite 连接，thread reaper 是 lifespan 单任务，锁是进程内 `_thread_lock`；`main.py` 直接把 app 对象交给 `uvicorn.run`，`--workers` 本来就无效。→ 不要 `deploy.replicas > 1`，不要上 K8s 多副本。
2. **`/` 静态挂载依赖源码树位置。** `server.py` 用 `Path(__file__).resolve().parents[3] / "web"` 找静态目录。用 `uv sync` 默认的可编辑安装（editable → 指向 `/app/src`）时，`parents[3]` 就是 `/app`，`/app/web` 存在，正常。**一旦改成 `--no-editable` 安装，这个路径会指向 site-packages 上级，`/` 会静默 404。**

## 2. 容器拓扑

```
Browser / Chatwoot Widget
        │ HTTPS
        ▼
  Caddy / Nginx (TLS, 单域名)
        │
        ├── /            → runtime:8000     (FastAPI + LangGraph, 单进程)
        └── /chatwoot    → chatwoot:3000    (可选，仅 L2)
                                   │
                     postgres:16 ──┴── redis:7

runtime ──► LLM API (SiliconFlow / ARK, 公网)
runtime ──► LightRAG :9621        (可选)
runtime ──► LangSmith             (可选)
runtime ──► /app/data  (volume: SQLite ×2)
```

## 3. 镜像构建

### 3.1 Dockerfile

```dockerfile
# syntax=docker/dockerfile:1.7
FROM python:3.14-slim

# uv 版本建议钉死为生成 uv.lock 的版本（pyproject 要求 uv_build>=0.12.5）
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

# 先装依赖，源码变更不击穿缓存
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# 拷贝源码：保持 /app/src 布局（editable 安装 + _web_dir 解析都依赖它）
COPY src ./src
COPY web ./web
COPY scripts ./scripts
RUN uv sync --frozen --no-dev

RUN useradd -m -u 10001 app \
 && mkdir -p /app/data \
 && chown -R app:app /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=25s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('AI_SERVICE_PORT','8000')+'/config',timeout=2)"

CMD ["ai-service-agent"]
```

要点：
- 不用 `curl`（slim 镜像没有），健康检查走 Python 标准库。
- 只 `COPY src web scripts`，不拷 `knowledge-base/`（那是 LightRAG 摄取源，运行时不用）、不拷 `data/`、不拷 `.env`。
- 非 root 运行；`/app/data` 归 `app` 所有，命名卷首次挂载会自动继承该属主。

### 3.2 .dockerignore

```
.git
.github
.venv
.uv-cache
.pytest_cache
.deepeval
.langgraph_api
.superpowers
.worktrees
.workbuddy-ai
.claude
tmp
data
.env
.env.*
*.db
*.log
docs
tests
```

`data` 与 `.env` 必须排除：`data/ai_service.db` 含历史会话与用户数据（体积随时间增长），镜像里带出去既污染又泄数据；`.env` 含真实密钥。

## 4. compose 编排

### 4.1 L0/L1：仅 Runtime

```yaml
name: ai-service-agent

services:
  runtime:
    build: .
    image: ai-service-agent:0.1.0
    env_file: [.env]
    environment:
      AI_SERVICE_HOST: 0.0.0.0
      AI_SERVICE_PORT: "8000"
      TZ: Asia/Shanghai
      THREAD_REAPER_INTERVAL_SECONDS: "1800"
    ports: ["8000:8000"]
    volumes:
      - runtime-data:/app/data
    extra_hosts:
      - "host.docker.internal:host-gateway"
    restart: unless-stopped
    # 不要加 --workers / replicas：见 §1 硬约束

volumes:
  runtime-data:
```

- 用**命名卷**而不是 Windows/macOS 的 bind mount：SQLite WAL 跨 9p / virtiofs / SMB 时锁语义不可靠，容易出现 `database is locked`。
- 需要看日志/备份时用 `docker compose cp` 或挂一个只读备份目录。

### 4.2 数据初始化（顺序敏感）

`scripts/seed_mock_db.py` 第 219 行是 `out.unlink()` —— **会删掉旧库重建**。所以：

```bash
# 1) 首次：造订单域库（只在空卷上跑一次）
docker compose run --rm runtime python scripts/seed_mock_db.py

# 2) 首次：把客户导成登录账号（默认密码 123456）
docker compose run --rm runtime python scripts/seed_auth_users.py

# 3) 之后不要再跑 seed_mock_db，否则用户改过的地址/工单会被抹掉
```

`ai_service.db` 不需要预造：`UserStore` / `MessageStore` 等在 `create_app` 里自建表。

### 4.3 L2：叠加 Chatwoot（profile 隔离，可选）

```yaml
services:
  chatwoot:
    image: chatwoot/chatwoot:latest
    profiles: ["chatwoot"]
    depends_on: [postgres, redis]
    environment:
      RAILS_ENV: production
      INSTALLATION_ENV: docker
      FRONTEND_URL: http://localhost:3000
      SECRET_KEY_BASE: ${CHATWOOT_SECRET_KEY_BASE:?set it}
      POSTGRES_HOST: postgres
      POSTGRES_USERNAME: chatwoot
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set it}
      POSTGRES_DATABASE: chatwoot
      REDIS_URL: redis://redis:6379
      ENABLE_ACCOUNT_SIGNUP: "true"
      DEFAULT_LOCALE: zh_CN
    ports: ["3000:3000"]
    command: bundle exec rails s -p 3000 -b 0.0.0.0

  chatwoot-worker:
    image: chatwoot/chatwoot:latest
    profiles: ["chatwoot"]
    depends_on: [chatwoot]
    environment: *chatwoot_env   # 同上，可用 YAML 锚点
    command: bundle exec sidekiq -C config/sidekiq.yml

  postgres:
    image: postgres:16-alpine
    profiles: ["chatwoot"]
    environment:
      POSTGRES_USER: chatwoot
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set it}
      POSTGRES_DB: chatwoot
    volumes: [pg-data:/var/lib/postgresql/data]

  redis:
    image: redis:7-alpine
    profiles: ["chatwoot"]
    volumes: [redis-data:/data]

volumes:
  pg-data:
  redis-data:
```

注意事项：
- Chatwoot 官方镜像体量大（Rails + Node 资产，首次拉取 ~2GB），且**注册管理员需要收验证邮件**。本地要加一个 Mailpit（SMTP `mailpit:1025`，Web 8025）并配 `SMTP_ADDRESS`，否则卡在验证邮件。
- 容器内 `CHATWOOT_BASE_URL` 要能被 **Runtime 服务端** 访问，同时 `/config` 把它返回给**浏览器**用。两个视角不同：
  - 生产：统一域名 `https://agent.example.com`（Caddy 反代 `/chatwoot` 或独立子域），两边都通。
  - 本机 demo：用**宿主机 LAN IP**（如 `http://192.168.1.20:3000`），浏览器和容器都能到达；不要写 `localhost`（容器内是它自己），也不要只写 `host.docker.internal`（部分宿主机浏览器解析不到）。

## 5. 环境变量矩阵（容器化必须改的）

| 变量 | 本地原值 | 容器内应设 | 原因 |
|---|---|---|---|
| `AI_SERVICE_HOST/PORT` | 默认 `0.0.0.0:8000` | 不变 | 已在 compose 显式声明 |
| `FAKE_MODEL` | `false` | L0 用 `true`，L1+ 用 `false` | fake model 不需要任何 key，可先验通路 |
| `CHATWOOT_BASE_URL` | `http://localhost:3000` | 公网域名或宿主机 LAN IP | 容器内 `localhost` 指向容器自身 |
| `APPROVAL_LINK_BASE_URL` | `http://127.0.0.1:8766` | 浏览器可达地址 | 审批卡按钮链接由坐席浏览器打开，127.0.0.1 会指向坐席自己 |
| `APPROVAL_LINK_CORS_ORIGINS` | 空 | 坐席所在 Chatwoot 源 | 注入脚本跨源 fetch 决策端点 |
| `LIGHTRAG_BASE_URL` | 默认 `http://localhost:9621` | 侧车服务名或 LAN IP；不用可留空 | 不可达只降级，不阻塞启动 |
| `SEAT_APPROVAL_SECRET` | 已设 | 必须设 | 未设时人工审批 fail-closed 返回 403 |
| `JWT_SECRET` + `AUTH_ENABLED` | `true` | 保持，且先 seed 用户 | 开了鉴权但没用户，登录必 401 |
| `THREAD_REAPER_INTERVAL_SECONDS` | 0（关闭） | 1800 | 否则 checkpoint 无限增长（单进程内跑，勿开多副本） |
| `TZ` | — | `Asia/Shanghai` | 容器默认 UTC，日志与时间锚点会错位 |
| `LANGSMITH_TRACING` | `true` | 按需；无 key 时置 false | 无 key 会产生上报告警 |

密钥仍只放 `.env`（`env_file` 注入），不发进镜像、不写进 compose 明文。

## 6. 启动与验证

```bash
docker compose build
docker compose up -d
docker compose logs -f runtime
```

验收（按 L0 → L3 逐级放行）：

```bash
# 1. 存活 + 配置注入
curl -s http://localhost:8000/config

# 2. 建会话
curl -s -X POST http://localhost:8000/sessions \
  -H 'Content-Type: application/json' -d '{"user_id":"u1"}'

# 3. SSE 一轮对话（应看到 token → tool_call → tool_result → done）
curl -N -X POST http://localhost:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"<上一步 conversation_id>","message":"查一下我的订单"}'

# 4. 静态页
curl -I http://localhost:8000/          # 期望 200 + text/html

# 5. L2 才验：Chatwoot 后台能收到 AgentBot 出站气泡、坐席审批卡按钮可点
```

## 7. 上线前必须补的缺口

| # | 缺口 | 影响 | 建议 |
|---|---|---|---|
| 1 | 无 `/health`、`/ready` | 编排层只能探 `/config`；`/config` 不检查 DB 与 LLM | 加 `/health`（进程存活）与 `/ready`（SQLite 可写 + checkpointer 可读） |
| 2 | `seed_mock_db.py` 是破坏性的 | 误跑即清空业务数据 | 加 `--force` 才允许覆盖，或首次初始化单独脚本 |
| 3 | SQLite 单写者 + 单进程 | 无法横向扩容、无法滚动更新零中断 | 单副本 + `restart: unless-stopped`；扩容需先换 Postgres checkpointer |
| 4 | 无镜像构建流水线 | 手工 build 易漂移 | GitHub Actions 构建 + 版本 tag（对应 `v0.1.0`） |
| 5 | Chatwoot 本地注册需邮件 | 首次部署易卡住 | compose 加 Mailpit |
| 6 | 审批链路对地址敏感 | 配错即按钮点不动（fail-closed） | 部署后走一遍 `docs/ops/chatwoot/seat-approval.js` 实机验证 |

## 8. 分阶段落地路线

| 级别 | 内容 | 外部依赖 | 目的 |
|---|---|---|---|
| L0 | runtime + fake model + 空卷 | 无 | 验证镜像、静态页、SSE、SQLite 卷 |
| L1 | 换真实模型（`LLM_*`） | LLM API | 验证 Router / Read / 工具链 |
| L2 | + Chatwoot + Mailpit | Chatwoot | 验证 Widget、Form Interrupt、坐席审批、Handoff |
| L3 | + Caddy HTTPS + 备份 + reaper | 域名/证书 | 对外可用 |

## 9. 备份与运维

```bash
# 一致性备份（SQLite 官方 VACUUM INTO，避免拷贝到半写状态）
docker compose exec runtime python -c \
  "import sqlite3;sqlite3.connect('/app/data/ai_service.db').execute(\"VACUUM INTO '/app/data/ai_service.bak.db'\")"
docker compose cp runtime:/app/data/ai_service.bak.db ./backup/

# 日常
docker compose logs --tail=200 runtime
docker stats --no-stream
```

checkpoint 清理走 `docs/ops/thread-checkpoint-cleanup.md` 的离线入口，不要手工删 `checkpoints` 表。
