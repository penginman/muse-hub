# 更新日志

版本号由根目录 `VERSION` 维护，后端 `app_version` 与前端 `package.json` 必须与其一致（有测试守护）。

## 1.1.18+pengin.1（fork）

### 上游同步
- 合并上游 `Mengv0320/muse-hub` `adc2318`（安全登录卡/云登录、角色卡与批量应用、账号中心、OpenAI 真流式、Phase 0 UX 补洞），fork 版本升为 `1.1.18+pengin.1`，结束与上游同名同版。
- 裁决保留 fork 差异：`write_team_rules` 不随上游删除，烧人格仍写 `AGENTS.md` 协作规范；审批同步双保留 fork 的状态变化广播与上游的凭据卡 `interaction.resolved` 广播。
- CDP Cookie 注入默认关闭：新增 `ENABLE_CDP_COOKIE_INJECTION`（默认 `false`），关闭时不解密、不注入，云端浏览器照常打开目标链接；审查确认后再显式开启。

## 1.1.18

### 修复
- **数据库连接池耗尽**：等待智能体/LLM 回复、审批与主动推送同步、额度/邀请码读取、附件下载和 Bridge 长轮询期间不再占用 SQLite 连接；连接池改为显式配置（默认 10 + 20 溢出，可用 `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` / `DB_POOL_TIMEOUT_SECONDS` 调整），避免 `QueuePool limit ... reached` 后调度与 Runner 一起卡死。

### 性能与 Token 优化
- 实时进度不再卡住误报：进度记录上限 20 条导致长任务文字冻结、35 秒即变黄警告；现心跳也刷新活动、连续 3 分钟无新进度才警告，媒体生成识别收紧（不再因内容提及 media 误报），工具进度带命令摘要。
- 长任务不再误报回复失败：等待改为「无活动超时」（默认 10 分钟无新进度才放弃，绝对上限 2 小时，可用 MUSE_REPLY_IDLE_TIMEOUT_SECONDS / MUSE_REPLY_MAX_SECONDS 调整）；超时不重发、不标失败，频道提示仍在后台执行并在完成后自动同步。新增 hubctl react 表情确认；Tier 2 文档与代码对齐。
- 频道模型重构第三阶段：频道记忆改为结论账本 + 分层按需搜索（账本/摘要/原始消息，hubctl memory-search），任务完成自动沉淀结论；记忆烧录入口隐藏，原生记忆优先。
- 频道模型重构第二阶段：右栏新增「话题」「成员」页签，可建话题串、在串内回复、设默认主管与成员频道角色；角色库/剧本入口隐藏（代码保留）。
- 频道模型重构第一阶段：新增话题串与按频道/话题/任务隔离的智能体会话绑定，频道可设默认主管与成员频道角色；不 @ 时默认主管接话，观察者不参与自动回复；任务可关联话题串与来源消息。
- **同一会话不重复塞长上下文**：每个智能体在每个频道的 Muse 会话只在首条（或会话重建、守则/职责变更）时注入完整守则与背景；后续只发原话和未见队友消息增量，阶段摘要/长期规则/成员名单变化时只补发变化的上下文，不再每条重复整套长文本。
- **极致省 Token（零上下文直发）**：开启 `context_pull_enabled` 时，群聊与私聊消息不再重复附带历史记录、提示栏或个人长期记忆；将「按需调用 `hubctl.py brief <频道ID>` 访问本地 API」写死进 `AGENTS.md` 烧录到 VM。
- **`@all` / `@mention` 与 `/discuss` 解耦**：普通 `@all` / 多成员提及回归并行直发，不再强行套用顺序圆桌讨论模板或向 Tier 1 写入【讨论沉淀】；仅显式 `/discuss` 进入顺序圆桌讨论，且讨论模板瘦身约 55%。
- **数据库与前端构建优化**：新增 SQLite 3 条高频复合索引（`agent_runs(channel_id, status)`、`agent_runs(agent_id, status)`、`messages(channel_id, id)`）；消除 `GET /api/channels` 和 `dispatch_service` 的 N+1 查询；`/api/media/{file_id}` 增加不可变浏览器缓存；消除 Vite 构建全部 5 条 Rollup 循环分包警告与动静态混用警告。

### Agent 分配与体验打磨
- **智能路由与安全转派**：群聊自动路由与 `@all` 自动跳过 `auth_expired` 失效成员，兜底优先交由空闲总管（`coordinator`）统筹；`running` 任务转派自动清租约、复位 `pending` 并取消旧 Run；转派回历史 `failed` 成员时复用重置为 `queued`。
- **全链路中文与交互打磨**：`@` 提及弹窗、派任务下拉、任务看板转派、频道成员管理统一按可用度排序并展示状态点与角色徽章；消除优先级/Run 状态/步骤类型英文裸露与侧边栏错别字；群聊头部展示实时在线人数；WebSocket 修复旧连接迟到 `onclose` 竞态并支持断网/切回标签页秒连。
- **角色卡批量应用**：角色卡新增「批量应用」可将同一角色一次写入多个直连 Muse 的 `SOUL.md` / `IDENTITY.md`，任一目标失败时自动恢复全部目标的文件、角色与身份氛围字段。

### 安全登录卡零阻力闭环
- 安全登录卡标题下显示目标站点域名；点击「在云端浏览器打开」直接复用内嵌 `CloudLoginModal`，不再裸跳新标签页。
- 云端浏览器打开安全登录卡时通过 CDP 注入已有 Muse Cookie，免二次登录直达目标站。
- 安全登录卡在 Muse 侧完成后标准广播 `interaction.resolved`，不再误发 `message.created` 通知。

### OpenAI 兼容网关
- `/v1/chat/completions` 对 hosted 成员启用真 SSE 流式：`httpx.AsyncClient.stream` 逐块读取上游 `chat.completion.chunk` 并立即转发，不再等完整回答后才发首字。
- `/v1` 白名单透传 `temperature`、`top_p`、`max_tokens`、`stop`、`presence_penalty`、`frequency_penalty`、`seed`、`tools`、`tool_choice` 等标准参数；非流式与流式 hosted 路径均生效。
- **Hosted 群聊多模态读图**：触发消息里的图片附件（最多 4 张、单张 ≤4MB）会转成标准 OpenAI `image_url` content 数组发给 hosted 模型，不再「看不见图」。
## 1.1.17

### 团队调度与协作
- Team Scheduler v1：`GET /api/tasks/scheduler-plan?channel_id=` 给出待派/阻塞分组、下一张任务、推荐成员与候选评分；看板新增 `SchedulerInsightBar`。
- Team Scheduler v2：`POST /api/tasks/{task_id}/assign` 一键派单，`GET /api/tasks/scheduler-overview` 跨频道总览，`blocked_by` 传递阻塞链（depth）。
- 验收交接修复：approve / reject / waiting_human 终态转移会释放被占用的 assignee；`scheduler-overview` 新增 `total_waiting_review`。

### 新增
- Muse 扩展接口补齐：session / node / library / browser-task 全链路接线，新增 `MuseExtensionsPanel` 与 `BrowserTaskPane`。
- 免密登录：设置 `ENABLE_PASSWORDLESS_LOGIN=true` 后，登录页通过 `GET /api/auth/login-options` 显示「免密登录」入口（`POST /api/auth/passwordless-login`）。
- 会话/成员列表与语音音色库分页（`ListPager`），语音目录按 `offset/limit` 真实翻页；移除成员目录右上角工具按钮；切换会话先展示再加载，不再整屏等待。
- 《角色剧情提示词规范》`docs/26-role-story-prompt-spec.md`：角色卡预设与创建器提示按规范补齐人设、背景剧情、语气、关系、目标、行为准则、拒绝升级与输出规范。
- 角色卡 × 协作剧本覆盖闭环：`rolePlaybookCoverage` 按 dispatch 规则统一 role + capabilities 匹配，剧本卡片显示就绪/缺口，启动弹窗可跳角色库补角色。
- Muse 原生能力补齐：防火墙审批改稿与放行、实时推送唤醒、军团素材与空间运行器、语音听写与朗读、诊断包导出。
- 虚拟头像补齐：原生形象资产保留 `r_` 版本号、`family` 与可预览路径，身份卡展示缩略图与资源计数，新增管理员头像缩略图代理。
- 虚拟头像动画：身份卡主头像优先播放 `status.idle` 动画视频（失败回退静态缩略图），形象资产新增 `video_path` / `video_loop`，新增 `GET /api/agents/{agent_id}/avatar-video` 代理。
- 邮箱设置可编辑并落库，支持重名实时检测；角色卡可覆盖 IDENTITY 语气。
- 任务看板展开项新增「上次执行检查点」卡片：展示 `checkpoint.summary`、保存时间与 `attempt_count`，续跑进度不再只藏在接口里。
- 成员列表（AgentCard）与聊天消息头像接入共享 `AgentAvatar`：优先播放 `status.idle` 动画，可静音循环，失败回退静态缩略图与首字；设置新增「界面与动效」tab 的头像动效开关（`localStorage: muse-avatar-motion`）。
- 消息会话列表的 DM 行头像也接入 `AgentAvatar`，不再只显示 handle 首字；现在列表、聊天消息和身份卡三处头像一致。
- 头像场景切换不再先清空再加载：新视频就绪前保留上一帧，`AgentAvatar` 视频补上 `poster` 缩略图，消除切换时的一瞬白屏。
- 头像切换补丁再修：`AvatarIdentityCard` 主头像也不在加载前清空旧视频；`AgentAvatar` 同一缩略图不再重取、重设 `poster`；视频加同图背景兜底。
- 虚拟头像场景联动：按 agent `status` / `current_step` / `progress` 选择 `status.working`、`status.making_something`、`status.waking`、`status.milestone_level_up` 动画，生图/视频/截图时不再只播 idle。
- Muse 账号生态只读面板：`GET /api/agents/{agent_id}/muse/ecosystem` 聚合 identity / wallet / announcements / onboarding（state/questions/tasks/variants/identity）/ feed prompt，按分区容错；原生能力新增「生态」tab。
- 群聊上下文按需拉取（默认开启；`CONTEXT_PULL_ENABLED=false` 可回退旧版）：synced 群聊提示只发阶段摘要与 `hubctl.py unread/memory` 指令，不再注入最近群聊窗口；新增 `GET/POST /api/agent-bridge/channels/{id}/memory`、`POST /api/agent-bridge/channels/{id}/read` 与 `hubctl.py memory` / `memory-add` / `seen`，频道成员带 `last_read_message_id` 游标。
- 群聊上下文按需拉取覆盖未烧录 persona 的 `muse_direct` 群聊成员：仍走精简提示但保留「你的专属职责」，不再回退到含团队守则与近期历史的完整提示。

### 修复
- 对话增量流按消息隔离，连续回复不再拼接，订阅句柄在异常、取消或超时后释放。
- 审批中心、素材库与军团画廊补充分页、空态与错误回收。
- 375px 断点下长英文与媒体元素溢出。
- 等待人工验收改为「等待人工审批」状态，不再显示过期的 live 进度。
- 停止任务会取消 `waiting_approval` run，不再残留「审核中」。
- 异常链内的 `GatewayError`（429/5xx）按可重试处理，`MuseDirectError` 文案取真实原因；轮询失败后 live 计时不再继续累加。
- `AddAgentModal` 的 Handle 行在窄屏不再挤压换行。
- Synced 群聊提示恢复上下文：阶段摘要、长期规则、期间队友消息与最近 8 条群聊窗口重新注入，不再只看当前一句。
- 协作剧本启动弹窗在角色覆盖不齐时禁用「创建任务链」并说明缺哪些角色，避免创建出永远无人可认领的待派任务链。
- 军团 `control-overview` 五个 section 使用独立 gateway slot，不再被同一把 `fleet` 锁串成 23.88s；`/muse/connectors` 去掉 consent/icon_url 等超大字段（451KB → 76KB），列表首屏不再被 281 条原始数据拖慢。
- UX 审计收尾：全池成员都在失败冷却时返回恢复秒数与健康巡检提示，不再静默清空冷却；云端浏览器并发上限提示点名占用窗口的成员并给出关闭建议。
- 成员目录桌面端恢复「更多」菜单（与移动端更多入口对齐）：额度总览、邀请码中心、全军团档案、记忆联搜、全军团作品墙、军团邮箱、角色模板库、系统设置重新可达。
- 跨源隔离响应头 `Cross-Origin-Opener-Policy` 只在 HTTPS / localhost 等可信来源下发，避免 HTTP IP 访问时浏览器控制台持续报 ignored 警告。

### 文档与工程
- README 首屏精简（279 → 51 行），完整正文移到 `docs/guide/features.md`；52 篇内部计划/审计稿归档到 `docs/internal/`。
- 一键安装路径补齐：README 加入 `docker pull ghcr.io/mengv0320/muse-hub:1.1.17`，`deploy/docker-compose.yml` 增加 `image` 与 `MUSE_HUB_TAG`。
- 新增 CSP 等安全响应头、后端 80% coverage gate、Dependabot、CODE_OF_CONDUCT；登录 token 改存 `sessionStorage`；构建按 vendor / 组件目录拆 chunk。
- Docker 镜像改为 linux/amd64 + linux/arm64 多架构构建；README 加入 Linux.do 社区认可页脚。
- 新增完整功能地图（README / PROJECT / docs 索引）。

## 1.1.14

### 新增
- 任务契约：创建任务可填写期望产出与逐条验收标准，任务详情与看板展开项直接展示，执行者不再靠猜交付边界。
- 幂等创建：`idempotency_key` 按频道与创建者唯一，网络重试或重复点击不会重复发任务卡、重复排队；重放返回原任务。
- 任务事件时间线：创建、转派、领取、状态变更写入 append-only `task_events`，详情按时间倒序展示最近 8 条，并记录操作者。

### 优化
- 前端组件归类：右侧抽屉拆为标签壳，任务看板独立为 `TaskBoardPanel`；智能派单拆为 `DispatchPreviewPanel`；新增 `TaskContractCard` 与 `TaskEventTimeline`，创建弹窗与看板均回到 300 行门禁内。

## 1.1.13

### 文档
- 新增《muse-task-coordinator 设计审查》：梳理任务契约、幂等键、依赖门控、事件 Trace、结果护栏与额度让行等可借鉴机制，并给出 Muse Hub 的落地优先级。

### 新增
- Muse 原生邀请码：批量读取全军团直连账号在 muse.ai 官方邀请面板中的邀请码、邀请链接、已邀请人数、剩余次数、分享文案与奖励信息，支持一键复制邀请码/链接/分享文案及单账号生成或刷新。
- 邀请码读取失败按账号隔离，Cookie 失效与上游异常分别提示，不影响其他账号查看。

## 1.1.11

### 新增
- Muse 额度中心：批量读取全军团直连账号的官方 Usage 数据，汇总平均周用量、额外词元总余额与最近重置日期，支持按已用比例排序、账号详情、重置倒计时与单账号刷新。
- 军团卡片与额度中心均支持 Cookie 失效、上游接口异常的逐账号隔离提示，不影响其他账号查看。

### 修复
- 任务抢单池：未指派任务会立即唤醒频道内的可用代理，CAS 租约保证只有一个代理执行，避免无响应或多个代理重复生成产物。
- 智能派单：能力标签改为必须全部匹配；周额度耗尽但仍有额外词元时仍可派单；额度中心不再把未知快照算作告急。
- 重新派发：先校验 task_card、活跃 run 与可用抢单池，排队失败会整体回滚并清除旧结果摘要，避免任务半提交。
- 额度刷新：新增 `ENABLE_QUOTA_REFRESH` 开关，测试环境默认关闭后台真实额度请求。
- 旁聊会话保活：后台按「成员 × 频道」绑定的 Meta 旁聊会话增量拉取异步下文，浏览器、截图、录屏这类“先回一句、稍后才出结果”的回复和附件不再丢失。
- 相邻的图文事件（正文与紧随其后的截图）合并为同一条消息。

## 1.1.10

### 优化
- 内置全军团公共守则升级为六条：协同防死循环、VM 浏览器过程旁白、文件/图片/视频回传规范、权限边界与安全红线、敏感凭证零复述、定时任务静默边界。
- 「全军团档案」弹窗默认模板同步更新。

## 1.1.9

### 修复
- 点「停止」后，Muse 的后台等待线程立即被协作式中断并释放工作槽位，后续 `@` 不再被卡在队列里。

## 1.1.8

### 新增
- 回传附件支持视频（mp4 / webm / mov）、音频（mp3 / wav / m4a / ogg）与 csv / json / docx / xlsx / pptx / zip 等类型，聊天气泡内联播放。
- VM 回传超过 50 MB 或特殊格式时，不再丢弃，自动生成「VM 直连下载」卡片。
- 媒体输出统一带 `X-Content-Type-Options: nosniff`，html / xml / zip / Office 强制按附件下载。

## 1.1.7

### 安全
- 登录限流只信任可信代理的 `X-Forwarded-For`，并增加按用户名的独立计数与容量上限。
- Runner 状态迁移全部走 CAS，已手动取消的运行不会再被改写为失败。
- 用户可见错误与 OpenAI 兼容层错误统一脱敏，不回显代理地址、内网 IP、Cookie 或堆栈。
- 新增 `POST /api/auth/ticket`：WebSocket 与下载使用 60 秒短期票据，管理员 JWT 不再进入 URL。
- Webhook 地址增加 SSRF 校验，拒绝回环、内网与云元数据地址。
- 阅后即焚凭证投递失败时给出不含密文的可见提示。

### 性能与稳定
- 实时进度接口批量查询，消除 N+1；VM 屏幕会话增加 30 分钟 TTL 回收。

### 测试
- 新增 18 场景全链路冒烟脚本（`backend/scripts/smoke_full_e2e.py`，支持 `readonly` 与 `sandbox` 两种模式）。

## 1.1.6

### 新增
- 实时进度条重构为固定单行，多成员同时运行时可展开滚动明细，支持单人停止与全部停止。
- 「全军团档案」：一处维护 `USER.md` 与 `AGENTS.md` 并烧录到所选 Muse，默认先备份。

### 修复
- 并发接力时按精确 `run_id` 关单，修复「一直停在正在发布回复」。

## 1.1.5

### 新增
- 烧录前自动备份到 VM 的 `your_files/backups/`；历史摘要生成器输出更干净的结论列表。

## 1.1.4

### 新增
- 旁聊会话隔离（`side_chat` / `main` / `custom`）与主动推送去向（`dm` / `general` / `off`）。
- 频道记忆一键烧录到 `MEMORY.md`，使用标记块增量合并，不破坏 VM 内已有内容。

## 1.1.3

### 新增
- 角色卡直写 VM 的 `SOUL.md` / `IDENTITY.md` / `AGENTS.md`；烧录后聊天只发送增量消息，不再每轮重复注入人设。

## 1.1.2

### 新增
- 执行中实时读取 VM 浏览器当前步骤并显示在进度条上；各成员独立工作线程，互不阻塞。

## 1.1.1

### 修复
- 隔离官方 Muse App 的私聊事件，不再串入群聊。

## 1.1.0

### 新增
- 一键巡检与无头续期、定时任务面板、频道记忆面板、系统设置（默认代理、OpenAI `/v1` Key）、VM 文件上传/下载/删除。
