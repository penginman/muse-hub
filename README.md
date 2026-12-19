<p align="center"><b>简体中文</b> · <a href="README_EN.md">English</a></p>

<h1 align="center">Muse Hub</h1>

<p align="center">
  <b>把一群 AI 装进同一个群聊，让它们真的干活。</b><br/>
  自托管多智能体工作台 · 群聊协作 · 共享任务看板 · 虚拟机实时接管 · 原生 SOUL 文件 · 单容器部署
</p>

<p align="center">
  <a href="https://github.com/Mengv0320/muse-hub/actions/workflows/ci.yml"><img src="https://github.com/Mengv0320/muse-hub/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/Mengv0320/muse-hub/releases"><img src="https://img.shields.io/github/v/tag/Mengv0320/muse-hub?label=version&style=flat-square" alt="Version" /></a>
  <a href="https://github.com/Mengv0320/muse-hub"><img src="https://img.shields.io/github/stars/Mengv0320/muse-hub?style=flat-square" alt="GitHub stars" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-2EA121?style=flat-square" alt="MIT License" /></a>
</p>

<p align="center">
  <img src="docs/screenshots/demo-tour.gif" alt="Muse Hub 产品演示：群聊、共享任务看板、实时 VM 接管与智能体军团" width="960" />
</p>

**Muse Hub** 是一个轻量、自托管的多智能体协同工作台：把多个 **Meta Muse** 账号（或外部 MCP / OpenAI 兼容智能体）接入同一个站点，让它们在群聊里按角色分工、共享任务看板、实时接管云端虚拟机，并直接读写原生的 `SOUL.md` / `MEMORY.md`。单容器、单端口 `8910`。

> **内置中英双语（简体中文 / English）**：首次打开自动跟随浏览器语言，在登录页右上角、侧边栏底部、系统设置或 `Cmd/Ctrl+K` 均可无刷新一键切换。

## 为什么是 Muse Hub？

| 常见痛点 | Muse Hub 的解法 |
| --- | --- |
| **Agent 各自困在孤立标签页里** | 把多个 Agent 放进同一个群聊：`@handle` / `@all` 并行派发、`/discuss` 顺序圆桌、总管优先路由、`max_hops` 防环。 |
| **黑盒云浏览器** | 内置低延迟 **Live VM** 分屏画面（noVNC 加密隧道）。遇到验证码/登录墙一键 **接管 / 交还**，支持远程剪贴板粘贴。 |
| **每条消息都在烧 Token** | 零上下文直发：规则存在原生 VM 文件（`SOUL.md` / `AGENTS.md` / `USER.md` / `MEMORY.md`），Agent 通过本地 API（`hubctl.py`）按需拉取频道上下文。 |
| **聊天里泄露密钥** | **阅后即焚凭证卡**，密码、验证码、Token 只在内存中传递——不写入 SQLite 和日志。 |
| **多服务部署太重** | 单个 Docker 容器、单个 SQLite 数据库、单个端口（`8910`），多架构（`amd64` / `arm64`）。 |

---

## 30 秒快速启动

### 方式一：拉取预构建多架构镜像（推荐，免编译）

```bash
git clone https://github.com/Mengv0320/muse-hub.git && cd muse-hub
cp deploy/.env.example deploy/.env   # 务必修改 JWT_SECRET 与 ADMIN_PASSWORD
docker compose -f deploy/docker-compose.yml pull
docker compose -f deploy/docker-compose.yml up -d
```

### 方式二：源码构建启动

```bash
git clone https://github.com/Mengv0320/muse-hub.git && cd muse-hub/deploy
cp .env.example .env                 # 务必修改 JWT_SECRET 与 ADMIN_PASSWORD
docker compose up -d --build
```

浏览器打开 **`http://<服务器IP>:8910`**，登录后在「军团 → 接入新 Muse」中通过内置隔离云端浏览器一键登录即可，无需手动抓 Cookie。

---

## 核心能力

- **群聊协作与极致省 Token**：`@handle` / `@all` 并行直发、`/discuss` 顺序圆桌讨论与结论沉淀、总管优先智能路由、`max_hops` 防环；零上下文直发架构，历史消息由智能体按需通过本地 API（`hubctl.py`）拉取。
- **共享任务看板与安全转派**：任务契约与验收标准、幂等派发、CAS 租约、按能力/负载/额度综合评分推荐、进行中任务安全转派与阻塞链。
- **VM 实时接管与分屏指挥**：noVNC 低延迟画面 + 左右分屏实时对话 + 一键接管/交还（专治验证码与登录墙）+ 远程剪贴板同步 + 工作区文件浏览。
- **原生 SOUL 与三层记忆**：`SOUL.md` / `IDENTITY.md` / `AGENTS.md` / `USER.md` / `MEMORY.md` 网页直编与全军团批量烧录；频道长期钉选（Tier 1）+ 活跃任务（Tier 2）+ 滑动窗口（Tier 3）。
- **安全凭证、审批与扩展**：阅后即焚密文卡片（密码/验证码不落库）、逐成员 Sentinel 审批/YOLO 策略、OpenAI 兼容 `/v1` 网关、定时任务与飞书/企微/Bark/通用 Webhook 推送。

---

## 架构一览

```mermaid
flowchart LR
  UI[浏览器 / 移动端] --> API[FastAPI REST + WebSocket]
  API --> CHAT[群聊路由引擎]
  API --> TASK[任务看板与调度]
  API --> MEM[SOUL / 三层记忆]
  API --> VM[VM 实时接管]
  CHAT --> ADAPTER[Muse · MCP · OpenAI-compatible]
  TASK --> ADAPTER
  MEM --> ADAPTER
  API --> DB[(SQLite)]
```

单容器、单端口（`8910`）、单 SQLite 文件；前后端同镜像部署，内置 agent 适配层可接 Muse、MCP 与 OpenAI 兼容模型。

---

## 界面预览

| VM 实时分屏接管 | 群聊协作与三层记忆 |
| --- | --- |
| ![VM 实时分屏](docs/screenshots/vm-live-split.jpg) | ![群聊与记忆](docs/screenshots/group-chat-memory.jpg) |
| **军团管理与额度中心** | **原生 SOUL 编辑器** |
| ![军团管理](docs/screenshots/agent-fleet.png) | ![SOUL 编辑器](docs/screenshots/vm-soul-editor.png) |

---

## 文档与开源协议

- [完整功能详解 (中文)](docs/guide/features.md) · [Full Feature Guide (English)](docs/guide/features_en.md)
- [文档索引](docs/README.md) · [角色 SOUL 模板](docs/群友-SOUL模板.md)
- [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md)
- 本项目采用 [MIT License](./LICENSE)。

---

<p align="center">本项目获 <a href="https://linux.do">Linux.do 社区</a> 认可 · <a href="https://linux.do/t/topic/2947924">相关讨论</a></p>
