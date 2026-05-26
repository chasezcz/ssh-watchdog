# SSH Watchdog — 设计文档

- 状态：Draft
- 日期：2026-05-26
- 作者：chase
- 适用环境：macOS 26.5 (Tahoe), Apple Silicon, OpenSSH 自带版本

## 1. 目标与非目标

### 1.1 目标

在本机 OpenSSH 服务上加一层观察 + 反向控制能力，所有交互通过 Telegram bot 和本机 CLI 完成：

1. **观察**：每当有人通过 SSH 登入本机，实时在 Telegram 收到通知（用户、源 IP、TTY、起始时间）；其后这个会话执行的每条命令也实时同步到 Telegram。
2. **反向控制（Telegram 端）**：踢掉某个会话、永久封禁某个源 IP、整个停掉 sshd（硬关：拒新连+踢旧连）。
3. **本机 CLI**：手动封 / 解封 / 列封禁 / 列当前会话 / 查历史会话与流量与命令、开关 sshd。
4. **降噪**：可以一键把"当前这个会话"加白名单——仅本次 TCP 连接生命周期内静默，不再向 Telegram 推送命令。

### 1.2 非目标

- 不做多用户访问控制（本机只允许 `chase` 一个账户登录）。
- 不做 GeoIP / 反查 / 风险打分。
- 不做命令内容过滤、终端 IO 录制（不抓 stdout/stderr，不替代 `script`/`ttyrec`）。
- 不做跨主机管控、集群化、审计合规出口。
- 不做 webhook 模式；走 Telegram 长轮询。

### 1.3 决策摘要

| 维度 | 决策 |
|---|---|
| 监控粒度 | 会话 + 命令实时（zsh `preexec` / bash `DEBUG trap`） |
| 触发面 | 仅 SSH 登录（`$SSH_CONNECTION` 非空时才上报），desktop/本地终端不上报 |
| 静默白名单 | 仅本次 TCP 连接（按 `SSH_CONNECTION` 4 元组识别） |
| 封禁语义 | 永久，直到手动解封；`pf` 表持久化到 SQLite，重启后恢复 |
| 关 sshd 语义 | 硬关：`systemsetup -setremotelogin off` + 杀已知 sshd 子 PID |
| 运行方式 | LaunchDaemon，root |
| 语言/工具链 | Python 3.12+，`uv` 管理依赖与 venv |
| Telegram | 长轮询，`python-telegram-bot` |
| IPC | 单一 Unix domain socket：`/var/run/ssh-watchdog.sock` |
| 状态存储 | SQLite：`/var/lib/ssh-watchdog/state.db` |

---

## 2. 用户故事

- **U1**：我从外网 ssh 进我的 mac。Telegram 立刻收到一条消息："chase from 1.2.3.4:54231 — TTY ttys003 — 14:30:11"，附三个按钮：`[静默本次] [踢掉] [封 IP 并踢]`。
- **U2**：我每敲一条命令，比如 `vim ~/.zshrc`，Telegram 在同一个会话消息底下看到这一行追加。如果一秒内连发多条，会被合并到一次编辑，避免刷屏。
- **U3**：我看到一条不像我自己的连接，点 `[封 IP 并踢]`。bot 把 IP 加进 `pf` 黑名单，杀掉这个 sshd 子进程，并回复 "已封禁 1.2.3.4，踢掉 PID 12345"。
- **U4**：我准备出门，担心被人撞库，在 Telegram 发 `/stop_ssh`。本机 sshd 立刻停服务，所有现存会话被踢。回家发 `/start_ssh` 恢复。
- **U5**：在本机我跑 `ssh-watchdog history --since 24h`，看到过去 24 小时所有 SSH 会话：每条会话一行，含起止时间、源 IP、上下行字节、命令条数；想看明细就 `ssh-watchdog show <session-id>`，逐条命令带时间戳。
- **U6**：我在 Telegram 发 `/bans` 查所有永久封禁列表，发现一个不再需要的 IP，发 `/unban 1.2.3.4` 解封。

---

## 3. 高层架构

```
┌──────────────────────────────────────────────────────────────────┐
│                          host (macOS)                            │
│                                                                  │
│   /etc/ssh/sshrc ──────┐                                         │
│   /etc/zshrc preexec ──┼──> Unix socket                          │
│   /etc/bashrc DEBUG ───┘    /var/run/ssh-watchdog.sock           │
│                                  │                               │
│   log stream (sshd) ─────────────┤                               │
│   nettop sampler  ───────────────┤                               │
│                                  ▼                               │
│                       ┌────────────────────┐                     │
│                       │  ssh-watchdog       │                    │
│                       │  daemon (root)      │                    │
│                       │  - event router     │                    │
│                       │  - SQLite store     │                    │
│                       │  - action executor  │                    │
│                       │  - Telegram bot     │                    │
│                       └─────────┬──────────┘                     │
│                                 │ pfctl / launchctl /            │
│                                 │ kill / systemsetup             │
│                                 ▼                                │
│                            macOS subsystems                      │
│                                                                  │
│   ssh-watchdog CLI ───── 同一 Unix socket（admin frame）─────────┘│
└──────────────────────────────────────────────────────────────────┘
                                  │
                                  ▼ HTTPS long poll
                              Telegram
```

四个边界都收敛到同一个 Unix socket。守护进程根据帧的 `kind` 字段路由到不同的 handler。

---

## 4. 组件

### 4.1 守护进程 `ssh-watchdog daemon`

- 以 root 运行（LaunchDaemon）。
- 子模块（同进程内的 asyncio task）：
  - **socket server**：监听 `/var/run/ssh-watchdog.sock`，权限 `0660`，owner `root:staff`（让 chase 不需 sudo 也能用 CLI）。每个连接一帧 JSON，UTF-8，行分隔。
  - **log stream subscriber**：`subprocess.Popen(["log", "stream", "--predicate", "process == 'sshd'", "--style", "ndjson"])`，按事件类型解析。
  - **nettop sampler**：每 30s 对当前所有 active session 的 sshd PID 列表跑 `nettop -P -L 1 -p <pid> -x`，更新 SQLite 累计字节。
  - **action executor**：执行 kill / pfctl / launchctl / systemsetup；所有外部命令走白名单参数构造，不允许 shell 拼接。
  - **Telegram bot**：`python-telegram-bot` 的 `Application` + 长轮询。
  - **state store**：SQLite，WAL 模式。
- 启动顺序：加载配置 → open SQLite → 校验 pf anchor 已加载 → 从 SQLite 把永久封禁表灌入 `pf` 表 → 拉起 socket / log stream / nettop / Telegram → 进入 event loop。
- 优雅退出：SIGTERM 时把 socket / log stream / Telegram 都关掉，等待 in-flight Telegram 投递完成后退出（最多 5s）。

### 4.2 sshrc hook（`/etc/ssh/sshrc`）

OpenSSH 在每个 SSH 登录后、用户 shell 启动前执行 `/etc/ssh/sshrc`（前提是用户没自定义 `~/.ssh/rc`）。这个钩子里：

```sh
#!/bin/sh
# ssh-watchdog: do not edit by hand
exec /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook sshrc \
  --ppid "$PPID" --user "$USER" --connection "$SSH_CONNECTION" --tty "$SSH_TTY" \
  </dev/null >/dev/null 2>&1 &
```

`hook sshrc` 子命令：
1. 立刻给守护进程发 `session.open`（含 sshd 子 PID = `$PPID`、4 元组、起始时间）。
2. fork 一个后台 watcher：循环 `kill -0 $PPID`，sshd 一退出就发 `session.close`，再退出。
3. 不阻塞用户 shell 启动（整个 hook 会被 sshd 的 sshrc 入口调用，但我们 `exec ... &` 把工作甩到后台立刻返回）。

注意：sshrc 不会被 sftp internal subsystem 调用。这种会话由 4.4 节的 log stream 兜底。

### 4.3 命令钩子

#### 4.3.1 zsh（主要 shell）

`/etc/zshrc` 末尾追加（用 marker 包起来便于 uninstall 移除）：

```zsh
# >>> ssh-watchdog
if [[ -n $SSH_CONNECTION && -S /var/run/ssh-watchdog.sock ]]; then
  __ssh_watchdog_preexec() {
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$1" \
      </dev/null >/dev/null 2>&1 &!
  }
  preexec_functions+=(__ssh_watchdog_preexec)
fi
# <<< ssh-watchdog
```

- 仅当在 SSH 会话内（`$SSH_CONNECTION` 非空）才挂钩——desktop 终端不会触发。
- socket 不存在则静默跳过（守护进程未运行不阻塞 shell）。
- 用 `&!` 让子进程脱离 zsh job 表，避免后台命令污染。
- 钩子开销：fork + exec Python = 一两百 ms。后续优化空间见 §13.4。

#### 4.3.2 bash

`/etc/bashrc` 追加等价 `DEBUG trap`：

```bash
# >>> ssh-watchdog
if [ -n "$SSH_CONNECTION" ] && [ -S /var/run/ssh-watchdog.sock ]; then
  __ssh_watchdog_preexec() {
    [ -n "$COMP_LINE" ] && return                      # 跳过补全触发
    [ "$BASH_COMMAND" = "$PROMPT_COMMAND" ] && return  # 跳过 prompt 自身
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$BASH_COMMAND" \
      </dev/null >/dev/null 2>&1 &
  }
  trap '__ssh_watchdog_preexec' DEBUG
fi
# <<< ssh-watchdog
```

#### 4.3.3 其他 shell

不挂钩，仅捕获 session 开关。spec 里写明这是已知限制。

### 4.4 Log stream 订阅

`log stream --predicate 'process == "sshd"' --style ndjson`，关心三类消息：

| sshd 消息子串 | 我们派生的事件 |
|---|---|
| `Accepted publickey for ... from ...` / `Accepted password for ...` | `session.open`（仅作 sshrc 的兜底——非交互/sftp 等没走 sshrc 的场景） |
| `session opened for user ... by ... uid=...` | 关联 sshd 子 PID（macOS 的 `pam_launchd` 会写出 PID） |
| `Transferred: sent X, received Y bytes` | `session.bytes_final` |
| `Connection closed by ...` / `Disconnected from ...` | `session.close`（兜底） |

为了拿到 `Transferred:` 行，需要把 `/etc/ssh/sshd_config` 的 `LogLevel` 从默认 `INFO` 改为 `VERBOSE`。安装脚本只追加 `LogLevel VERBOSE`，并在卸载时恢复。

### 4.5 nettop sampler

每 30s 取一次：

```
nettop -P -L 1 -p <pid1> -p <pid2> ... -x -J bytes_in,bytes_out
```

把每个 pid 的累计字节落到 `sessions.bytes_in / bytes_out`。会话关闭时若 sshd VERBOSE 日志已给出 `Transferred:`，以 sshd 的为准（更准），否则保留 nettop 最后一次采样值。

### 4.6 Telegram bot

- 库：`python-telegram-bot ≥ 21`，`Application` + `JobQueue`。
- 模式：长轮询，`getUpdates`。
- 鉴权：`config.toml` 里 `allowed_chat_ids = [<int>]`；任何不在白名单里的 update 直接丢弃，并在 daemon log 写一行 warning（不要回包以免被刷屏）。
- 命令：详见 §8。
- 网络抖动：内置重试 + 指数退避。

### 4.7 CLI `ssh-watchdog`

子命令：

```
ssh-watchdog daemon                       # LaunchDaemon 调用
ssh-watchdog hook sshrc --ppid ... ...    # /etc/ssh/sshrc 调用
ssh-watchdog hook cmd   --connection ...  # shell preexec/DEBUG 调用

ssh-watchdog setup                        # 交互式首次安装
ssh-watchdog uninstall                    # 撤销所有系统改动

ssh-watchdog ban <ip> [--reason TEXT]
ssh-watchdog unban <ip>
ssh-watchdog bans

ssh-watchdog sessions                     # 当前活跃会话
ssh-watchdog history [--since 24h]
ssh-watchdog show <session-id>            # 单会话明细：命令时间线 + 字节

ssh-watchdog mute <session-id>
ssh-watchdog unmute <session-id>

ssh-watchdog stop-ssh
ssh-watchdog start-ssh
ssh-watchdog status                       # 健康检查：daemon、sshd、pf、socket
```

`hook *` 子命令永远是非阻塞 fire-and-forget；socket 失败也 exit 0，不卡 shell 启动。

---

## 5. 数据模型 (SQLite)

```sql
CREATE TABLE sessions (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  user          TEXT NOT NULL,
  src_ip        TEXT NOT NULL,
  src_port      INTEGER NOT NULL,
  dst_ip        TEXT NOT NULL,
  dst_port      INTEGER NOT NULL,
  sshd_pid      INTEGER NOT NULL,
  tty           TEXT,
  opened_at     TEXT NOT NULL,             -- ISO 8601
  closed_at     TEXT,                      -- NULL = 进行中
  close_reason  TEXT,                      -- 'logout' | 'killed' | 'banned' | 'sshd_stopped' | 'orphaned'
  bytes_in      INTEGER NOT NULL DEFAULT 0,
  bytes_out     INTEGER NOT NULL DEFAULT 0,
  bytes_source  TEXT,                      -- 'sshd_verbose' | 'nettop' | 'unknown'
  muted         INTEGER NOT NULL DEFAULT 0,
  tg_message_id INTEGER,                   -- 用于 editMessageText 追加命令
  tg_chat_id    INTEGER
);
CREATE INDEX idx_sessions_open ON sessions(closed_at) WHERE closed_at IS NULL;
CREATE INDEX idx_sessions_src ON sessions(src_ip, opened_at);

CREATE TABLE commands (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  ran_at      TEXT NOT NULL,
  shell_pid   INTEGER NOT NULL,
  cmd         TEXT NOT NULL
);
CREATE INDEX idx_commands_session ON commands(session_id, ran_at);

CREATE TABLE bans (
  ip          TEXT PRIMARY KEY,
  reason      TEXT,
  banned_at   TEXT NOT NULL,
  banned_by   TEXT NOT NULL                -- 'telegram' | 'cli' | 'auto'
);

CREATE TABLE meta (
  key         TEXT PRIMARY KEY,
  value       TEXT NOT NULL
);
-- meta keys: schema_version, sshd_status_override (manually stopped?)
```

---

## 6. IPC 协议

Unix socket 上每条消息是一行 UTF-8 JSON（NDJSON），收到 `\n` 即一帧。客户端可以发完一帧立刻关闭（hooks 这么用），也可以保持长连接（CLI 的 `sessions --watch` 这么用）。

### 6.1 入站帧（hook → daemon）

```json
{"kind": "session.open",  "ts": "...", "user": "chase", "ssh_conn": "1.2.3.4 54231 192.168.1.10 22", "tty": "ttys003", "sshd_pid": 12345}
{"kind": "session.close", "ts": "...", "ssh_conn": "1.2.3.4 54231 192.168.1.10 22", "sshd_pid": 12345}
{"kind": "cmd",           "ts": "...", "ssh_conn": "1.2.3.4 54231 192.168.1.10 22", "shell_pid": 12350, "cmd": "vim ~/.zshrc"}
```

`ssh_conn` 4 元组是会话主键。`sshd_pid` 在 hook 端是 `$PPID`，hook 写错也无伤，daemon 以 4 元组 join。

### 6.2 入站帧（CLI → daemon，admin 类）

```json
{"kind": "admin.ban",      "ip": "1.2.3.4", "reason": "manual", "by": "cli"}
{"kind": "admin.unban",    "ip": "1.2.3.4"}
{"kind": "admin.bans"}
{"kind": "admin.sessions"}
{"kind": "admin.history",  "since_seconds": 86400}
{"kind": "admin.show",     "session_id": 42}
{"kind": "admin.mute",     "session_id": 42}
{"kind": "admin.unmute",   "session_id": 42}
{"kind": "admin.kill",     "session_id": 42}
{"kind": "admin.stop_ssh"}
{"kind": "admin.start_ssh"}
{"kind": "admin.status"}
```

### 6.3 出站帧（daemon → CLI）

```json
{"ok": true,  "data": {...}}
{"ok": false, "error": "no such session"}
```

`kind` 在 hook 类帧里 daemon 不回包（fire-and-forget）。admin 帧 daemon 总是回一帧再关闭。

---

## 7. macOS 子系统集成

### 7.1 sshd_config

仅追加一行 `LogLevel VERBOSE`，用 marker 包起来：

```
# >>> ssh-watchdog
LogLevel VERBOSE
# <<< ssh-watchdog
```

`launchctl kickstart -k system/com.openssh.sshd` 重载。

### 7.2 pf anchor

新建 `/etc/pf.anchors/ssh-watchdog`：

```
table <ssh_bans> persist
block in quick proto tcp from <ssh_bans> to any port 22
```

在 `/etc/pf.conf` 末尾追加：

```
# >>> ssh-watchdog
anchor "ssh-watchdog"
load anchor "ssh-watchdog" from "/etc/pf.anchors/ssh-watchdog"
# <<< ssh-watchdog
```

`pfctl -f /etc/pf.conf && pfctl -E`。守护进程通过：

```
pfctl -a ssh-watchdog -t ssh_bans -T add  <ip>
pfctl -a ssh-watchdog -t ssh_bans -T delete <ip>
pfctl -a ssh-watchdog -t ssh_bans -T show
```

操作。重启后 pf 表会清空，daemon 启动时从 SQLite `bans` 表灌回。

### 7.3 sshd 开关

- 关：`systemsetup -setremotelogin off` → 监听 socket 关闭，新连接被拒；然后对 SQLite 中所有 `closed_at IS NULL` 的 sshd_pid 发 `kill -HUP`，杀掉现存会话。
- 开：`systemsetup -setremotelogin on`。
- 失败处理：`systemsetup` 偶发要求 GUI 授权，备选 `launchctl bootout system/com.openssh.sshd`（开机时已加载）+ `launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist`。

### 7.4 LaunchDaemon plist

`/Library/LaunchDaemons/dev.chase.ssh-watchdog.plist`：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>           <string>dev.chase.ssh-watchdog</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/ssh-watchdog/.venv/bin/ssh-watchdog</string>
    <string>daemon</string>
  </array>
  <key>RunAtLoad</key>       <true/>
  <key>KeepAlive</key>       <true/>
  <key>StandardOutPath</key> <string>/var/log/ssh-watchdog/daemon.log</string>
  <key>StandardErrorPath</key><string>/var/log/ssh-watchdog/daemon.log</string>
  <key>ProcessType</key>     <string>Background</string>
</dict>
</plist>
```

---

## 8. Telegram UX

### 8.1 会话通知格式

```
🟢 SSH session opened
chase @ ttys003
from 1.2.3.4:54231
opened 14:30:11
```

附 `InlineKeyboardMarkup`：

```
[🔇 Mute] [⛔️ Kill] [🚫 Ban + Kill]
```

### 8.2 命令追加

每条命令通过 `editMessageText` 把命令块追加进同一条消息：

```
🟢 SSH session opened
chase @ ttys003
from 1.2.3.4:54231
opened 14:30:11

▸ 14:30:13 ls -la
▸ 14:30:18 vim ~/.zshrc
▸ 14:31:02 git status
```

合批策略：1.5s 内同会话累积的命令合并为一次 edit。消息超过 4000 字符时收尾该消息（追加 `… (truncated, see CLI 'show <id>')`），后续命令切到一条新消息（保留同样的 InlineKeyboard）。

会话关闭时，把消息标题从 🟢 改为 🔴（或 ⚫️ 表示主动 kill / 🚫 表示被 ban），并追加结尾行：

```
🔴 closed 14:35:22 — 5m11s — 12 cmds — ↑3.2 KB ↓18.6 KB
```

### 8.3 Slash 命令

| 命令 | 行为 |
|---|---|
| `/sessions` | 列当前活跃会话，每条带 `[Kill] [Ban+Kill]` 按钮 |
| `/bans` | 列永久封禁，每条带 `[Unban]` 按钮 |
| `/unban <ip>` | 文本形式解封 |
| `/stop_ssh` | 硬关 sshd（确认按钮 → 真正执行） |
| `/start_ssh` | 开 sshd |
| `/status` | daemon / sshd / pf / 当前会话数 / 永封数 一览 |
| `/history [N]` | 列最近 N 小时（默认 24）的会话；按钮 `[Show]` 跳到细节 |

CallbackQuery 的 data 用紧凑格式 `kill:<sid>` / `ban:<sid>` / `mute:<sid>` / `unban:<ip>` / `stop:confirm`，全部经过白名单 chat_id 校验。

---

## 9. 失败模式与恢复

| 故障 | 行为 |
|---|---|
| daemon 崩了 | LaunchDaemon `KeepAlive` 自动重启；shell hooks 写 socket 失败时静默跳过，**绝不阻塞用户登录或命令执行** |
| Telegram 不可达 | 事件继续写 SQLite，但**不缓存推送**——网络恢复后只推**新**事件，不补发历史（避免大量旧消息冲爆聊天）；状态可在 `/history` 里查 |
| socket 文件丢失 | daemon 启动时若文件存在先 `unlink` 再 `bind`；CLI 找不到 socket 时报错并提示用 `launchctl kickstart` 拉起 |
| pf 重启被清空 | daemon 启动时从 SQLite `bans` 表把所有 IP 灌回 pf 表 |
| sshrc 没执行（sftp / scp / `ssh host cmd`） | log stream 兜底产生 `session.open` / `session.close`，但拿不到命令明细——明确写在告警里："no shell hook (sftp/non-interactive)" |
| `Transferred:` 没出现（连接被强杀） | `bytes_source = 'nettop'`，可能少几秒最后的字节，可接受 |
| 死会话清理 | daemon 启动时扫所有 `closed_at IS NULL` 的会话，对每个 `sshd_pid` 发 `kill -0`，不存在的标记为 `closed_at = now`、`close_reason = 'orphaned'` |
| 用户切换到 fish/csh 等无 hook 的 shell | session 开关有，命令明细缺；`session.muted=0` 仍然推 session 通知，命令通知缺席 |

---

## 10. 安全模型

### 10.1 凭据

- bot token 与 chat_id 写到 `/etc/ssh-watchdog/config.toml`，权限 `0600 root:wheel`。
- token **不进 git**（`.gitignore`），开发期可以放在项目根 `.env` 但 setup 时拷到 `/etc/ssh-watchdog/config.toml`。

### 10.2 Telegram 授权

- 只接受 `effective_chat.id ∈ allowed_chat_ids` 的 update / callback。
- 不接受未列出的人，即便他知道 bot 用户名（Telegram bot 默认任何人都能私聊）。
- 长轮询拉到的是 Telegram → 我们的内部消息流，不开本地端口。

### 10.3 socket 权限

- `/var/run/ssh-watchdog.sock` 模式 `0660`，owner `root:staff`，让 chase 不需 sudo 调 CLI。
- hook 类帧无副作用、纯写日志；admin 类帧才会触发 `pfctl/launchctl/kill`，所以即便有第二个 staff 账号（未来扩展）也只能控制守护进程行为，不能任意提权。

### 10.4 命令执行

- 守护进程对外部命令一律走 `subprocess.run([...], shell=False)`，参数构造严格按白名单。
- `pfctl` 的 IP 参数先走 `ipaddress.ip_address()` 校验，拒绝任何不可解析的输入。

### 10.5 命令记录的隐私

- 我们只记录命令行（`preexec` 拿到的 `$1` / `$BASH_COMMAND`），不记 stdin/stdout、不记环境变量、不记 sudo 密码（密码不在命令行参数里）。
- 但用户可能在命令行里直接写 token 或 password（如 `curl -H "Authorization: Bearer ..."`），这些会被原样记录并推到 Telegram。**这是已知的、刻意的取舍**（这就是审计的本质）。spec 里写明，不再做正则脱敏（容易漏，且会让用户产生虚假的安全感）。

---

## 11. 项目布局与打包（uv）

### 11.1 仓库结构

```
ssh-watchdog/
├── pyproject.toml
├── uv.lock
├── README.md
├── .env.example                    # 范例，不含真 token
├── .gitignore
├── src/
│   └── ssh_watchdog/
│       ├── __init__.py
│       ├── __main__.py             # python -m ssh_watchdog → cli
│       ├── cli.py                  # argparse 入口
│       ├── daemon.py               # 进程主体
│       ├── config.py
│       ├── db.py                   # SQLite schema & repo
│       ├── ipc.py                  # socket 协议帧编解码
│       ├── hooks.py                # `hook sshrc` / `hook cmd` 子命令
│       ├── telegram_bot.py
│       ├── log_stream.py           # log stream subscriber
│       ├── nettop.py               # 采样器
│       ├── actions.py              # ban / unban / kill / stop_ssh / ...
│       └── installer.py            # setup / uninstall
├── system/
│   ├── ssh-watchdog.plist          # LaunchDaemon 模板
│   ├── ssh-watchdog.pf.anchor      # pf anchor 模板
│   └── sshrc.sh                    # /etc/ssh/sshrc 模板
├── tests/
│   ├── test_ipc.py
│   ├── test_db.py
│   ├── test_actions.py             # 用 fake exec
│   ├── test_log_stream_parser.py
│   └── integration/
│       └── test_end_to_end.py      # 起 daemon、模拟 hook、模拟 callback
└── docs/
    └── superpowers/
        └── specs/
            └── 2026-05-26-ssh-watchdog-design.md   # 本文
```

### 11.2 `pyproject.toml` 关键片段

```toml
[project]
name = "ssh-watchdog"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "python-telegram-bot>=21",
  "tomli; python_version < '3.11'",
]

[project.scripts]
ssh-watchdog = "ssh_watchdog.cli:main"

[tool.uv]
dev-dependencies = [
  "pytest>=8",
  "pytest-asyncio",
  "ruff",
  "mypy",
]
```

### 11.3 部署路径

| 路径 | 内容 |
|---|---|
| `/opt/ssh-watchdog/` | `uv sync` 生成的项目副本 + `.venv` |
| `/etc/ssh-watchdog/config.toml` | `0600 root:wheel`，含 bot token 与 chat ids |
| `/var/lib/ssh-watchdog/state.db` | SQLite，`0600 root:wheel` |
| `/var/log/ssh-watchdog/daemon.log` | 守护进程日志 |
| `/var/run/ssh-watchdog.sock` | IPC，`0660 root:staff` |
| `/etc/ssh/sshrc` | 上文模板（若已有则被 `>>>/<<< ssh-watchdog` marker 包起来追加） |
| `/etc/zshrc`, `/etc/bashrc` | 同上，marker 内追加 |
| `/etc/ssh/sshd_config` | 追加 `LogLevel VERBOSE` |
| `/etc/pf.anchors/ssh-watchdog` | pf anchor |
| `/etc/pf.conf` | 追加 anchor 引用 |
| `/Library/LaunchDaemons/dev.chase.ssh-watchdog.plist` | LaunchDaemon 描述 |

---

## 12. 安装 / 卸载流程

### 12.1 `ssh-watchdog setup`

交互式：

1. 提示输入 bot token（默认从仓库根 `.env` 的 `TELEGRAM_BOT_API` 读，若有）。
2. 提示输入 allowed chat id；可以现场让用户给 bot 发一条 `/start`，setup 临时启动一个 `getUpdates` 拉取来确认 chat id。
3. 把项目 rsync 到 `/opt/ssh-watchdog/`，跑 `uv sync --frozen`。
4. 写 `/etc/ssh-watchdog/config.toml`、创建 `/var/lib/ssh-watchdog/`、`/var/log/ssh-watchdog/`。
5. 把 sshrc / zshrc / bashrc / sshd_config / pf.conf 按 marker 追加；备份原文件到 `/etc/ssh-watchdog/backup/`。
6. 写 LaunchDaemon plist；`launchctl bootstrap system /Library/LaunchDaemons/dev.chase.ssh-watchdog.plist`。
7. `pfctl -f /etc/pf.conf`。
8. `launchctl kickstart -k system/com.openssh.sshd` 让 sshd 重读 config（启用 VERBOSE）。
9. 自检：`ssh-watchdog status` 应全绿。

### 12.2 `ssh-watchdog uninstall`

倒序执行：bootout daemon → 移除所有文件追加（按 marker 块剔除）→ 卸 plist → 移除 pf anchor、重载 pf → 重载 sshd → 删 `/opt/ssh-watchdog/`、`/etc/ssh-watchdog/`、`/var/lib/ssh-watchdog/`（提示是否保留 SQLite 历史）。

---

## 13. 测试策略

### 13.1 单元

- `test_ipc.py`：帧编解码 / 大消息 / 截断 / 非法 JSON。
- `test_db.py`：会话生命周期、orphan 清理、ban 表持久化。
- `test_actions.py`：`actions.execute(...)` 用 fake `subprocess` 替身验证拼出的 argv 和分支。
- `test_log_stream_parser.py`：喂真实 log 样本（在 spec 仓库 `tests/fixtures/`），断言事件抽取。
- `test_telegram_bot.py`：用 PTB 自带的 `ApplicationBuilder().updater(None)` 模式 + Update 构造器，验证 callback → admin frame 转换。

### 13.2 集成

- `test_end_to_end.py`：
  - 起 daemon（root 不需要——把 socket 路径替换成 `tmp_path`，pfctl/launchctl/systemsetup 全 monkeypatch 成 fake 二进制）；
  - 通过 socket 模拟 sshrc → cmd → close 事件；
  - 断言 SQLite 状态、Telegram outbound（拦截 PTB 的 send_message）、CLI `sessions/history/show` 输出。

### 13.3 手动验收清单

- [ ] 从另一台机器 ssh 进来，Telegram 5s 内收到通知。
- [ ] 在 SSH 内敲命令，5s 内 Telegram 看到追加。
- [ ] 在 desktop 终端敲命令，**不**触发推送。
- [ ] 点 "Mute"，命令仍写 SQLite 但不再推送，断开重连仍正常推送。
- [ ] 点 "Kill"，连接立即断；CLI `sessions` 看不到。
- [ ] 点 "Ban + Kill"，断开后重新 ssh 同一 IP 应被 pf 拦截（`Connection refused` / 超时）。
- [ ] `/stop_ssh`，新连接 `Connection refused`；`/start_ssh` 恢复。
- [ ] CLI `ssh-watchdog history --since 1h` 列表正确，`show <id>` 命令时间线正确。
- [ ] `nettop` 累计与 sshd VERBOSE `Transferred:` 在数十 KB 量级一致（差 < 5 KB）。
- [ ] 重启 mac，daemon 自启，pf 永封表自动恢复。
- [ ] sftp 一次：session 开关捕获，命令缺席（应有，按设计）。

### 13.4 性能 / 后续优化

- shell hook 的 `fork+exec python` 单次约 100–200ms。如果用得多发现卡顿，可把 hook 替换成一个 ~30 行的 Go/Rust 静态二进制 `ssh-watchdog-hook`，专门负责"拼一行 JSON 写 socket"，开销降到 < 5ms。**第一版不做。**

---

## 14. 已知限制 / 未来工作

- **不抓终端 IO**：用户在 vim 里改了什么不会被记录。需要这种粒度时，要单独搭 `script(1)` / `ttyrec`。
- **fish/csh** 无命令钩子：第一版只支持 zsh / bash；其他 shell 仅会话级。
- **sftp / `ssh host cmd`** 命令明细缺：sshrc 不跑、preexec 不挂；只能拿 session 开关。
- **GeoIP / 风险打分**：不做。
- **多人协作 / RBAC**：不做（单用户 Mac）。
- **macOS 升级**：每次大版本（27、28…）需要复测 pam 模块、`log` 谓词字段名、`systemsetup` 行为是否变化。
- **替换 `systemsetup`**：如果 Apple 在某版本里把 `setremotelogin` 移除（可能性存在），降级到 `launchctl bootout/bootstrap`。

---

## 15. Open Questions（开发中再回答）

- LaunchDaemon 启动时 `pf` 是否一定先于我们就绪？若否，加一段 `pfctl -E && pfctl -f /etc/pf.conf` 的 ensure 逻辑。
- `python-telegram-bot` 的 `editMessageText` 在大量并发命令（连发 100 条）时是否会触发 Telegram 的 rate limit；若是，把合批窗口从 1.5s 提到 3s 或对每个会话维持一个发送队列。
- Tahoe 上 `nettop -p <pid>` 的输出列在某些场景为空；准备好回退到 `lsof -i -p <pid>` 抓套接字 + 内核统计。
