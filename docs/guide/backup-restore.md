# 备份与恢复手册

Muse Hub 的数据由四部分组成，**缺一不可**，备份时必须分清：

| 部分 | 位置（容器内 / 宿主机） | 自动备份？ |
| --- | --- | --- |
| 数据库 | `/app/data/muse.db`（`deploy/data/muse.db`） | ✅ 进程内定时快照 |
| 上传附件 | `/app/data/uploads/` | ❌ 需自行拷贝 |
| 云端浏览器登录态 | `/app/data/profiles/` | ❌ 需自行拷贝 |
| 频道共享工作区 | `/app/data/shared-workspaces/`（或 `SHARED_WORKSPACE_DIR`） | ❌ 需自行拷贝 |
| 密钥配置 `.env` | `deploy/.env` | ❌ **必须另行加密备份** |

> ⚠️ **不要在运行中直接拷贝 `muse.db`**。数据库是 WAL 模式，热拷贝可能拿到
> 不一致的文件（丢事务或直接损坏）。自动快照用 SQLite 的 `VACUUM INTO`
> 生成，事务一致，可以在运行中安全执行。

## 自动快照

默认开启（`ENABLE_BACKUP=true`），行为如下：

- 每 `BACKUP_INTERVAL_HOURS`（默认 24）小时生成一份快照，进程启动后先检查
  是否到期，到期立即补一份；之后每小时检查一次。
- 快照目录默认是数据库同目录的 `backups/`（即 `deploy/data/backups/`），
  可用 `BACKUP_DIR` 改到别处（相对路径相对于 `backend/`）。
- 文件名带 UTC 时间戳：`muse-scheduled-20261219-120000Z.db`。
- **轮转：保留最近 7 天每天最新一份 + 此前 4 周每周最新一份**，更旧的自动
  删除。轮转只删自己生成的快照文件，不碰目录里的其他文件。
- **升级前快照**：启动时若检测到应用版本变化（与上次成功启动的版本标记
  `backups/.last-run-version` 不同，或老库首次启用本功能），会在执行数据库
  迁移**之前**先生成 `muse-preupgrade-<新版本>-<时间戳>Z.db`，保留最近
  4 份。若升级前快照失败，服务会**停止启动**并在日志里说明原因，避免无
  回滚点地迁移；修复备份目录后重启即可，确需跳过可临时设
  `ENABLE_BACKUP=false`。
- 每份快照生成后都会跑 `PRAGMA integrity_check` 校验，通过才落盘；
  快照文件权限 `600`、目录权限 `700`（库里含加密凭证与令牌哈希）。
- 最近一次备份的结果写在 `backups/last-backup.json`（成功/失败、文件名、
  时间），定时备份失败也会记在这里并打错误日志，下个周期自动重试。

手动立即备份一份（例如大改配置前）：

```bash
docker compose exec muse-hub python -m app.services.backup_service
# 输出快照完整路径；本地开发则在 backend/ 下运行同一命令
```

## `.env` 必须分开备份（最重要）

快照**不包含** `.env`，这是故意的：

- `JWT_SECRET` 同时是登录令牌的签名钥和库内加密凭证（Cookie、API Key 等）
  的 Fernet 加密根钥。**数据库快照 + 原 `JWT_SECRET` 才是完整的恢复单元**；
  丢了 `JWT_SECRET`，快照能打开，但里面的加密凭证永远解不开，所有登录
  态失效。
- 因此 `.env` 要**加密后**备份到与数据库快照**不同的位置**（密码管理器、
  age/gpg 加密后放另一台机器或云盘），不要和快照放一起，不要提交到
  git，不要明文发到聊天里。放一起等于把钥匙和锁放同一个抽屉。

## 异地拷贝

快照和数据在同一块盘上，盘坏了全没。建议定期把以下内容拷到另一台机器
（rsync / restic / 任意备份工具均可）：

- `deploy/data/backups/`（自动快照，已一致性校验，可直接拷）
- `deploy/data/uploads/`、`deploy/data/profiles/`、
  `deploy/data/shared-workspaces/`（文件型数据，运行中拷贝至多丢最近
  几秒的新文件；要严格一致就停服后拷）
- `.env` 的加密副本（单独存放，见上一节）

## 恢复步骤

以 Docker Compose 部署为例（路径按你的实际部署调整）：

1. **停服**，确保没有进程还在写库：

   ```bash
   cd deploy && docker compose down
   ```

2. **留底**：把当前 `data/` 整个改名保存（如 `data.broken-20261219/`），
   不要直接覆盖，出问题还能退回来比对。

3. **校验快照**再用它（容器镜像里没有 `sqlite3` 命令行，用 Python）：

   ```bash
   python3 -c "import sqlite3;print(sqlite3.connect('file:data/backups/muse-scheduled-XXXXXXXX-XXXXXXZ.db?mode=ro',uri=True).execute('PRAGMA integrity_check').fetchone()[0])"
   # 必须输出 ok
   ```

4. **放回数据库**：把选定的快照拷成 `data/muse.db`，并删掉旧的
   `data/muse.db-wal`、`data/muse.db-shm`（残留的 WAL 会污染恢复后的库）：

   ```bash
   cp data/backups/muse-scheduled-XXXXXXXX-XXXXXXZ.db data/muse.db
   rm -f data/muse.db-wal data/muse.db-shm
   ```

5. **放回文件数据**：把同一时间点的 `uploads/`、`profiles/`、
   `shared-workspaces/` 备份放回 `data/` 下。附件与库里的记录是按文件
   ID 对应的，时间点差太多会出现「消息在、附件没了」。

6. **放回 `.env`**：使用与该快照**同期的原 `.env`**，尤其是原
   `JWT_SECRET` 一字不改。若只能用新 `JWT_SECRET`，服务能启动，但库内
   加密凭证全部解不开，需要逐个重新登录/填钥。

7. **启动并验证**：

   ```bash
   docker compose up -d
   curl http://127.0.0.1:8910/api/health
   ```

   然后登录面板确认：频道与消息在、附件能打开、智能体列表正常、
   定时任务还在。若恢复的是升级前快照，还要把镜像 tag
   （`MUSE_HUB_TAG`）退回升级前的版本再启动，避免新代码再次迁移旧库。

## 常见问题

- **快照目录越来越大？** 轮转只保留 7 日 + 4 周 + 4 份升级前快照；
  若单份快照本身很大，说明库里消息/附件元数据多，先确认不是异常膨胀。
- **改了 `BACKUP_DIR` 后多出一份升级前快照？** 版本标记在快照目录里，
  换目录等于标记丢失，启动时会多打一份快照，属预期行为。
- **`ENABLE_BACKUP=false` 后再开启？** 重新开启后的第一次启动会先打一份
  升级前快照（标记缺失按升级处理），之后恢复正常节奏。
- **schema 版本与迁移快照？** 库内 `schema_version` 表记录已应用的迁移
  版本；启动时若有待迁移且是已有库，会先打一份
  `muse-preupgrade-schema<旧>-to-<新>-*.db` 快照再迁移，快照失败则停止
  启动。库版本高于代码时也停止启动（防旧代码跑新库），此时升级代码或
  恢复旧快照。无 `schema_version` 的旧库首次启动会全量跑一遍幂等迁移
  建立基线。
- **uploads 越来越大？** 附件 GC 默认每日运行：无任何库内引用的附件
  超过 7 天宽限后删除（`ATTACHMENT_GC_GRACE_DAYS` 可调，
  `ENABLE_ATTACHMENT_GC=false` 关闭）；被引用的附件永不删。设
  `UPLOADS_QUOTA_BYTES` 后，GC 报告配额水位（默认 80% warn、100%
  over），只是预警不硬删。手动预演：
  `python -m app.services.attachment_gc_service --dry-run`。
