# AvatarLive 内置抖音直播采集服务

本目录基于 DyHub（MIT License，版权与许可见 [LICENSE](LICENSE)）的源码集成，起点为 `ymstar/dyhub` 的 `f8f55a7`。AvatarLive 的 Docker Compose 在部署时构建此目录，并让 API 通过内部地址 `http://dyhub:8757` 订阅直播事件。无需单独克隆或部署 DyHub。

本集成仅使用 Chromium 浏览器采集内核，未引入轻量内核及其第三方签名资产。首次启动自动创建默认游客账号；游客态可采集公开的评论、进场、点赞等事件。礼物等需要登录态的数据，可在部署环境的 `.env` 中设置 `DYHUB_COOKIE` 并重新部署。该值不应提交到 Git。

容器仅在 Compose 内网提供管理 API，不映射宿主机端口；账号和 Cookie 保存在 `dyhub_data` 数据卷。已有直播间绑定仍由 AvatarLive 数据库管理，API 启动时会恢复已启用的数据源。
