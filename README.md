# Langfuse Session Provider

部署在 Langfuse 所在网络中的轻量 Python 服务：定期从 Langfuse 拉取 observation，按 `userId`、`sessionId`、`traceId` 归档，并只导出可明确确认属于用户的 Prompt，供 `vibecoding-assessor` 做逐人分析。

## 能力边界

- 使用 Langfuse Public API 的 Basic Auth 拉取 `/api/public/v2/observations`；
- 以 `userId` 作为被评估开发者的稳定标识，以 `sessionId` 汇总全部会话；没有明确用户 Prompt 的 session 也会保留在会话列表中；
- 本地 SQLite 增量存储，水位线同步并带可配置回看窗口；
- 仅接受明确标记为 `user`、`human`、`end_user` 的消息。`system`、`assistant`、`tool`、`developer` 和未知角色一律不进入 Prompt 数据集；
- 保留并导出评估所需的结构化过程信息：输入/缓存输入/输出/推理/总 Token、模型、时间线、工具名和类别、工具结果、Change 与验证信号、生成输出长度；
- 内置 Basic Auth / API Token 保护网页和接口；
- 提供按用户查询、按用户导出、手动同步和周期同步；
- 支持按个人或批量创建评估任务：批量任务会拆分为个人任务，由本机 Codex Worker 按队列逐一调用 `vibecoding-assessor`。

Langfuse 的 `userId` 与 `sessionId` 必须在采集端正确上报；没有 `userId` 的 observation 会被保存为原始数据，但不会出现在任何用户的 Prompt 导出中。

Langfuse v2 默认不会返回 I/O、模型和 usage 字段；本服务默认请求 `core,basic,time,io,metadata,model,usage` 字段组，不能删除 `io`、`metadata`、`model`、`usage`，否则 Prompt、Token 或工具分析会不完整。

## 多个 Langfuse 数据空间

默认使用一套 `LANGFUSE_BASE_URL` / `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`，其数据空间 ID 为 `default`。如需查看多个 Langfuse 项目或多套 Key 下的用户数据，在服务器配置目录创建 `langfuse-spaces.json`，可从 [示例](deploy/config/langfuse-spaces.example.json)复制：

```json
{
  "spaces": [
    {"id":"engineering-prod", "label":"研发生产空间", "base_url":"https://langfuse.example.com", "public_key":"pk-lf-...", "secret_key":"sk-lf-..."},
    {"id":"customer-service", "label":"客服空间", "base_url":"https://langfuse.example.com", "public_key":"pk-lf-...", "secret_key":"sk-lf-..."}
  ]
}
```

再在 `langfuse-session-provider.env` 中设置：

```ini
LANGFUSE_SPACES_FILE=/config/langfuse-spaces.json
```

Docker 部署时 `/config` 已映射到宿主机的 `CONFIG_DIR`；因此该 JSON 文件应与环境配置放在同一个受控目录并设为仅运维账号可读。网页只显示空间名称和 ID，绝不返回 Key。切换空间后，同步水位线、Observation、Prompt、用户、下载包和评估队列均严格按空间隔离；即使不同空间出现同名 `userId`，也不会合并。

## 快速启动

```bash
cd /path/to/langfuse-session-provider
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env，至少配置 Langfuse Key 和服务端登录口令
set -a; . ./.env; set +a
python -m app.main
```

访问 `http://<server>:8080`。浏览器使用 `APP_ADMIN_USERNAME` / `APP_ADMIN_PASSWORD` 登录。

生产环境请使用 Gunicorn，且启用内置周期同步时务必只启动一个 worker：

```bash
gunicorn --workers 1 --bind 0.0.0.0:8080 'app.wsgi:app'
```

若需要多 worker，请关闭内置周期同步，改用 cron 或任务平台定时调用同步接口，避免多个 worker 重复拉取：

```bash
curl -u "$APP_ADMIN_USERNAME:$APP_ADMIN_PASSWORD" \
  -H 'Content-Type: application/json' -H 'X-LSP-Action: sync' \
  -X POST http://127.0.0.1:8080/api/v1/sync -d '{}'
```

也可以在 Langfuse 同一台服务器使用 Docker Compose 部署：

```bash
cp .env.example .env
# 编辑 .env；同一 Docker 网络内可将 LANGFUSE_BASE_URL 写为 Langfuse 服务名和端口
docker compose up -d --build
```

容器默认只启动一个 Gunicorn worker，以确保周期同步器不会重复运行。

## 一键 Docker 部署（推荐）

镜像、配置、SQLite 数据分离：配置文件和数据目录都映射到宿主机物理盘，不会被容器重建或镜像升级覆盖。

```bash
cd /path/to/langfuse-session-provider
./scripts/docker-build.sh
./scripts/docker-run.sh
```

首次运行会在 `runtime/config/langfuse-session-provider.env` 创建配置模板并退出。填写 Langfuse 地址、Key 和本服务账户密码后，再执行一次：

```bash
./scripts/docker-run.sh
```

默认宿主机目录：

| 内容 | 宿主机物理目录 | 容器目录 |
| --- | --- | --- |
| 配置与密钥 | `runtime/config` | `/config`（只读） |
| SQLite 与归档运行数据 | `runtime/data` | `/data` |

也可以指定服务器任意物理盘路径和端口：

```bash
CONFIG_DIR=/srv/langfuse-provider/config \
DATA_DIR=/mnt/ai-data/langfuse-provider \
HOST_PORT=18080 \
./scripts/docker-run.sh
```

停止服务：

```bash
CONFIG_DIR=/srv/langfuse-provider/config DATA_DIR=/mnt/ai-data/langfuse-provider ./scripts/docker-stop.sh
```

## Codex 报告 Worker

网页服务不会在容器内执行 Codex。它只将每位用户、每个时间范围的 `assessment-input.json` 与真实用户 Prompt 冻结到 `DATA_DIR/assessment-jobs/<job_id>/input/`。这样 Codex Worker 不需要、也不应该拥有 Langfuse 密钥。

在**安装了 Codex CLI 且已经安装 `vibecoding-assessor` skill 的宿主机**上运行：

```bash
cd /path/to/langfuse-session-provider
DATA_DIR=/mnt/ai-data/langfuse-provider ./scripts/codex-worker.sh
```

Worker 会通过共享 SQLite 领取任务，并用共享目录锁确保一个 `DATA_DIR` 同时只有一个 Worker。因此，网页的“批量生成”会在后端拆成逐人的队列，而不是并发启动多个 Codex。完成后报告会落在任务目录的 `output/report.html` 与 `output/report.md`，可从网页查看或下载。

首次部署前，请以运行 Worker 的专用低权限系统账号完成 Codex 登录，并在配置中设置 `CODEX_SKILL_PATH`，指向包含 `SKILL.md` 的 `vibecoding-assessor` 目录。Worker 启动时会把该目录符号链接到该账号的 `$CODEX_HOME/skills/vibecoding-assessor`，并在报告缺少固定模板章节时拒绝任务，绝不接受通用 fallback 报告。Worker 默认只允许 Codex 写入当前任务目录；不要把 `--dangerously-bypass-approvals-and-sandbox` 放入 `CODEX_EXEC_EXTRA_ARGS`。如需指定 Codex 路径、模型或其他非敏感 CLI 参数，可在启动 Worker 的 shell 环境中设置：

```bash
CODEX_COMMAND=/usr/local/bin/codex \
CODEX_SKILL_PATH=/srv/codex-skills/vibecoding-assessor \
CODEX_EXEC_EXTRA_ARGS='--model gpt-5.3-codex' \
DATA_DIR=/mnt/ai-data/langfuse-provider \
./scripts/codex-worker.sh
```

`CODEX_EXEC_EXTRA_ARGS` 仅用于运维预先配置的固定参数，不能从网页传入。

### 后台运行 Worker

测试环境或单机部署可使用后台管理脚本；它会在共享数据目录写入 PID 和日志，不会读取或输出 Langfuse / 平台凭据：

```bash
./scripts/codex-worker-background.sh start
./scripts/codex-worker-background.sh status
./scripts/codex-worker-background.sh logs
./scripts/codex-worker-background.sh stop
```

若 Docker 使用了自定义 `DATA_DIR`，在同一份 `runtime/config/langfuse-session-provider.env` 中设置 `WORKER_DATABASE_PATH` 与 `WORKER_JOBS_PATH` 为宿主机绝对路径，或在启动命令前设置 `DATA_DIR`。不要把容器内 `/data/...` 填给 Worker。该脚本可跨 SSH 退出持续运行，但不会在主机重启后自动恢复；正式生产环境建议使用 systemd 以获得开机自启和自动重启。

## API

所有接口均要求 HTTP Basic Auth，或请求头 `X-API-Key: <APP_API_TOKEN>`。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/healthz` | 存活探针，不含数据 |
| `POST` | `/api/v1/sync` | 同步。body 可选 `space_id`、`from` / `to`，使用 ISO 8601 时间 |
| `GET` | `/api/v1/users?space=&from=&to=` | 指定空间与周期内的用户、会话数和 Prompt 数 |
| `GET` | `/api/v1/users/{user_id}/sessions?space=&from=&to=` | 指定空间内的用户会话列表 |
| `GET` | `/api/v1/users/{user_id}/export?space=&from=&to=` | 导出给 `vibecoding-assessor` 的标准化数据 |
| `GET` | `/api/v1/users/{user_id}/download?space=&from=&to=` | 下载原始 observation 与结构化评估数据 ZIP |
| `POST` | `/api/v1/assessments` | 为一个用户创建评估任务，body：`user_id`、`space_id`、可选 `from` / `to` |
| `POST` | `/api/v1/assessments/batch` | 为多位用户创建个人评估任务，body：`user_ids`、`space_id`、可选 `from` / `to` |
| `GET` | `/api/v1/assessments?space=` | 查看指定空间的个人任务队列与状态 |
| `POST` | `/api/v1/assessments/{job_id}/retry` | 将失败的个人任务按原始冻结输入重新入队 |
| `DELETE` | `/api/v1/assessments/{job_id}` | 删除尚未被 Worker 领取的排队任务及其冻结输入 |
| `GET` | `/api/v1/assessments/{job_id}/report` | 内嵌查看 HTML 报告；追加 `?format=md` 下载 Markdown |

导出格式为 `langfuse-assessment-input/1.0`。它以用户为边界，将该用户在周期内的全部 session 合并；每个 session 同时包含真实用户 Prompt、过程事件、Token 字段、模型和工具聚合，满足 `vibecoding-assessor` 的 Prompt、Token 价值和执行过程分析所需字段。原始 AI 输出、代码和工具参数只保留在服务端 SQLite 的原始 observation 中，默认不会通过导出 API 下发。

字段映射与不能仅靠 Langfuse 推断的边界见 [数据契约](docs/assessment-data-contract.md)。

下载 ZIP 是受保护的原始数据交付通道，内容包括 `observations.jsonl`（原始 Langfuse observation）、`assessment-input.json`、`user-prompts.jsonl`、`manifest.json` 和说明文件。文件名使用数据日期范围与用户标识，例如 `langfuse_20260801-20260831_zhangsan.zip`。原始 observation 可能含 AI 输出、代码、工具参数或工具结果，下载后应只存放在受控本地环境。可通过 `ARCHIVE_MAX_OBSERVATIONS` 限制单个下载包的记录数，默认 200,000。

## 接入约定

请在写入 Langfuse 时确保：

1. 每条 trace/observation 带稳定 `userId`；
2. 同一个会话的链路带相同 `sessionId`；
3. 消息保留明确 `role`，特别是 `user`；
4. 工具调用、系统提示词、AI 输出和用户原文不要混在一个无角色标识的纯文本字段中；
5. 不向 Langfuse 写入密钥、令牌和不必要的敏感数据。

## 安全与部署

- 生产环境不能留空 `APP_ADMIN_PASSWORD` 和 `APP_API_TOKEN`；至少配置其中一个。
- 将 `.env`、SQLite 数据目录和 Langfuse 密钥放到备份、访问控制和加密策略之内。
- 建议通过 HTTPS 反向代理部署，限制管理端访问网段。
- `LANGFUSE_SECRET_KEY` 只能存在服务器环境变量中，不能下发到浏览器或评估报告。
- Codex Worker 使用独立低权限账号运行，只共享 `provider.db` 与 `assessment-jobs` 物理目录；不要将整个用户主目录、代码库根目录或 Langfuse 配置目录挂给 Worker。

## 测试

```bash
python -m unittest discover -s tests -v
```
