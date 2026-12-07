# SynLive API

AI 数字人直播中控平台后端（FastAPI）。当前提供账号、积分、直播间配置、LLM 和推流编排能力。

## 目录结构

```
app/
  main.py                 # FastAPI 入口（CORS / lifespan / 路由挂载）
  core/                   # config(pydantic-settings)、logging(loguru)
  api/v1/                 # health / auth / billing / llm / live_rooms / live_runs 路由
  db/                     # SQLAlchemy engine、Base 和请求级 Session
  models/                 # live_rooms / platform_connections / live_runs 持久化模型
  repositories/           # 数据访问与版本冲突处理
  services/               # LLM、计费、账号和媒体 supervisor
  schemas/                # 请求/响应模型
migrations/               # Alembic 数据库迁移
```

## 本地运行（无需 Docker）

```bash
cd apps/api
# 配置统一在项目根目录 .env（见根 .env.example）；本地 uvicorn 开发可复制一份到本目录：
cp ../../.env.example .env     # 填入 LITELLM_LLM_API_KEY 等当前所需配置
# 用项目根目录已有的 .venv（Python 3.13）
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

打开 http://localhost:8000/docs 看 Swagger。

## 接口速览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 存活检查 |
| GET | `/health/ready` | 就绪检查（LLM 配置和默认模型） |
| GET | `/api/v1/llm/models` | 可用 LLM 列表（GPT/DeepSeek/Gemini/Doubao）+ 默认模型 |
| POST | `/api/v1/llm/chat` | 非流式对话（OpenAI messages 风格） |
| POST | `/api/v1/llm/chat/stream` | SSE 流式对话（meta→content…→done） |
| GET | `/api/v1/llm/persona` | 默认数字人主播人设 |
| GET/POST | `/api/v1/live-rooms` | 查询或创建直播间控制台配置 |
| GET/PUT | `/api/v1/live-rooms/{id}` | 读取或保存直播间配置 |
| POST | `/api/v1/live-rooms/{id}/copy` | 复制直播间 |
| POST | `/api/v1/live-rooms/{id}/publish` | 发布直播间配置 |
| GET | `/api/v1/live-rooms/{id}/data-source` | 查询该直播间的抖音采集状态 |
| POST | `/api/v1/live-rooms/{id}/data-source/connect` | 启动该直播间的 DyHub 采集 |
| POST | `/api/v1/live-rooms/{id}/data-source/disconnect` | 停止该直播间的 DyHub 采集 |
| GET/POST | `/api/v1/platform-connections` | 查询或新增加密的通用 RTMP 连接 |
| GET/PUT | `/api/v1/platform-connections/{id}` | 读取或更新平台连接（不返回密钥） |
| POST | `/api/v1/platform-connections/local-rtmp-self-test` | 向内置 SRS 短暂推送 H.264/AAC 测试画面，不连接外部平台 |
| POST | `/api/v1/platform-connections/{id}/test` | 测试公网 RTMP 服务器可达性 |
| POST | `/api/v1/live-runs/preflight` | 服务端权威开播预检（不通过时不会创建运行记录） |
| POST | `/api/v1/live-runs` | 幂等创建持久化开播运行记录 |
| GET | `/api/v1/live-runs/{id}` | 查询运行记录和目标状态 |
| POST | `/api/v1/live-runs/{id}/start` | 启动媒体 supervisor，等待浏览器 WHIP 源并转推，或启动显式启用的测试源 |
| POST | `/api/v1/live-runs/{id}/stop` | 请求停止运行记录并回收 FFmpeg/SRS 推流进程 |
| GET | `/api/v1/live-analytics/report` | 查询当前账号直播运行、推流目标、本地预览和已接收互动事件报告 |
| GET | `/api/v1/business-analytics/overview` | 查询所有直播间的服务总览统计 |

## 配置

**docker 部署**统一读项目根目录 `.env`（见根 `.env.example`），api 容器通过 compose 的 `env_file` 自动注入。关键项：

- `LITELLM_LLM_BASE_URL` / `LITELLM_LLM_API_KEY`：DeepSeek/LiteLLM 兼容接口。
- `DATABASE_URL`：直播间控制台配置数据库；Docker Compose 默认连接 PostgreSQL。
- `PLATFORM_ENCRYPTION_KEY`：URL-safe Base64 编码的 32 字节主密钥，用于 AES-GCM 加密 RTMP 密钥。生产环境必须由 Secret Manager 注入。
- `LIVE_RUN_ALLOW_TEST_PATTERN`：是否允许服务端接受测试画面源，默认 `false`；只用于本地媒体链路联调，不能替代真实浏览器媒体网关。
- `MEDIA_SUPERVISOR_ENABLED`：是否启用进程隔离的 FFmpeg 媒体 supervisor，默认 `true`。
- `SRS_INTERNAL_RTMP_URL`：API 容器发布内部源流的 SRS 地址，Compose 默认 `rtmp://srs:1935/live`。
- `SRS_INTERNAL_API_URL`：supervisor 检测浏览器源流状态的 SRS API，Compose 默认 `http://srs:1985`。
- `SRS_PUBLIC_WHIP_PATH`：返回浏览器的同源 WHIP 路径，默认 `/rtc/v1/whip/`；Caddy 将其转发到 SRS。
- `SRS_CANDIDATE`：SRS WebRTC 对浏览器公布的 IP，部署时必须设置为浏览器可达地址。
- `DYHUB_BASE_URL`：Docker Compose 默认指向内置采集服务 `http://dyhub:8757`；仅使用外部采集器时覆盖。
- `DYHUB_COOKIE`：可选的抖音登录 Cookie；游客态可采集公开互动，礼物数据需要登录态。

API 容器启动时自动执行 `alembic upgrade head`。浏览器保存直播间时使用版本号做冲突检查，避免旧页面静默覆盖较新的配置。

## 抖音真实数据接入

开播后点击直播控制台顶部的“抖音数据”，粘贴已开播的直播间页面链接，确认持续采集已勾选并保存。Compose 会自动启动内置的浏览器采集服务；API 从链接提取房间号，通过内部地址订阅 SSE，再把事件写入 `platform_live_events`。弹窗会显示采集状态和已接收事件数；也可在“直播间列表”查看评论、点赞等摘要，并进入直播分析、用户分析或市场洞察。首次部署会自动创建游客采集账号，无需另行安装采集器。变更 `DYHUB_COOKIE` 后需重启采集服务，已有直播间连接需重连。

AvatarLive 的 API 负责房间映射、事件落库和分析报表；仓库内 `apps/dyhub` 服务负责抖音页面采集和登录态。采集器不提供抖音官方订单、GMV 或商品点击数据，这些字段需要由订单系统或其他数据源回传到通用 webhook。

通用 RTMP 连接将服务器地址与推流密钥分开保存，接口响应只包含密钥末四位。连接测试会拒绝内网、回环和保留地址，防止平台测试接口被用于 SSRF；测试通过仅代表服务器可达，不代表 OAuth、互动或电商权限已经授权。没有平台推流凭据时，可先运行本机 RTMP 自检：API 会生成两秒 H.264/AAC 测试画面并发布到内置 SRS，验证 FFmpeg、RTMP 和 SRS 链路后立即停止，不会连接任何外部平台。

开播运行记录会保存发布时的直播间配置快照和每个 RTMP 目标的加密凭据快照。服务端预检要求直播间已发布、配置版本一致、目标启用且最近测试通过、凭据可解密、输出为 RTMP / H.264，并且操作者确认地址来源合法。`browser_ingest` 使用服务端生成的不可预测流名和同源 WHIP 地址：supervisor 在 `starting` 状态等待 SRS 检测到浏览器最终画面，再为每个目标启动独立 FFmpeg；短时断流有恢复宽限期，目标进程退出按指数退避重试。`test_pattern` 仍须显式开启且只用于联调。停播或 API 重启会回收/标记未完成任务。

窗口采集模式不创建上述服务端 `live-run`：它在浏览器控制台本机把合成媒体通过 WebRTC 送入 `/live/program` 节目窗口，由平台官方直播伴侣捕获并负责开播。该模式不需要 RTMP 目标，但节目窗口与官方客户端必须运行在同一台电脑，平台真实开播状态也不会自动回传。
