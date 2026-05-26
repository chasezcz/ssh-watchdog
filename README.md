# SSH Watchdog

macOS SSH 登录监控 + Telegram bot 中文通知 + 反向控制。

当有人通过 SSH 登入你的 Mac 时，Telegram bot 会实时推送：
- 谁登录了、从哪个 IP、在哪个 TTY
- 会话中执行的每条命令（zsh / bash）
- 点击按钮即可踢人、封禁 IP、关掉 sshd

## 快速开始

### 前置条件

- macOS 26+ (Tahoe)，Apple Silicon
- Python 3.12+，[uv](https://docs.astral.sh/uv/)
- 一个 Telegram bot token（通过 [@BotFather](https://t.me/BotFather) 创建）

### 配置

项目根目录创建 `.env`（已 gitignore）：

```
TELEGRAM_BOT_API=你的bot_token
TELEGRAM_ALLOWED_CHAT_IDS=你的chat_id
```

> 找 chat_id：先给 bot 发一条 `/start`，然后在终端执行：
> ```bash
> curl -s "https://api.telegram.org/bot<你的token>/getUpdates" | python3 -m json.tool | grep '"id"'
> ```

### 安装

```bash
# 需要 sudo（会修改 /etc、/Library 等系统路径）
sudo uv run ssh-watchdog install
```

安装完成后，`ssh-watchdog` 命令全局可用（已创建 `/usr/local/bin/ssh-watchdog` 符号链接），无需 `uv run`。

安装过程会：
1. 从 `.env` 读取 bot token，或提示手动输入
2. 部署到 `/opt/ssh-watchdog/`
3. 修改 `/etc/ssh/sshrc`、`/etc/zshrc`、`/etc/bashrc`（用 marker 包裹，可逆）
4. 开启 sshd `LogLevel VERBOSE`（用于统计流量）
5. 加载 pf 防火墙 anchor（用于封禁 IP）
6. 启动 `LaunchDaemon`（开机自启、崩溃自动重启）

### 卸载

```bash
sudo uv run ssh-watchdog uninstall
```

移除 symlink、marker 块、LaunchDaemon，恢复原样。

---

## 使用说明

### 守护进程

守护进程由 LaunchDaemon 管理，开机自启、崩溃自动重启。

```bash
sudo launchctl kickstart -k system/dev.chase.ssh-watchdog   # 重启
sudo launchctl bootout system/dev.chase.ssh-watchdog        # 停止
```

### 查看状态

```bash
ssh-watchdog status
```

输出示例：
```
守护进程: 运行中 (socket: /var/run/ssh-watchdog.sock)
活跃会话: 2
封禁 IP:  1
```

### 查看当前连接

```bash
ssh-watchdog sessions
```

输出示例：
```
  🟢 #1  chase @ ttys003  来自 1.2.3.4:54231  打开于 2026-05-26T14:30:11+08:00  ↑2048B ↓1024B
```

### 查看历史记录

```bash
ssh-watchdog history                    # 过去 24 小时
ssh-watchdog history --since 2h         # 过去 2 小时
ssh-watchdog history --since 7d         # 过去 7 天
ssh-watchdog show 42                    # 会话 #42 的详细命令时间线
```

### 封禁 / 解封 IP

```bash
ssh-watchdog ban 1.2.3.4                # 封禁（永久，重启后自动恢复）
ssh-watchdog ban 1.2.3.4 --reason "撞库"  # 封禁 + 备注
ssh-watchdog unban 1.2.3.4              # 解封
ssh-watchdog bans                       # 查看封禁列表
```

### 静默某个会话

```bash
ssh-watchdog mute 42                    # 不再推送该会话的命令
ssh-watchdog unmute 42                  # 取消静默
```

### 关闭 / 开启 SSH 服务

```bash
ssh-watchdog stop-ssh                   # 硬关：拒新连接 + 踢掉所有现有会话
ssh-watchdog start-ssh                  # 重新开启 sshd
```

### 查看日志

```bash
tail -f /var/log/ssh-watchdog/daemon.log
```

---

## Telegram Bot 命令

| 命令 | 说明 |
|------|------|
| `/start` | 确认 bot 运行中 |
| `/status` | 查看状态 |
| `/sessions` | 列当前连接，带 `[踢掉]` `[封禁+踢]` 按钮 |
| `/bans` | 列封禁列表，带 `[解封]` 按钮 |
| `/unban <ip>` | 文本解封 |
| `/stop_ssh` | 关 sshd（带确认按钮） |
| `/start_ssh` | 开 sshd |
| `/history` | 最近会话记录 |

SSH 登录通知自带三个按钮：

- **静默** — 本次连接不再推送命令
- **踢掉** — 立即断开
- **封禁+踢** — 断开并永久封禁该 IP

---

## 架构

```
shell hooks (sshrc/zsh/bash)  ──>  Unix socket  ──>  守护进程（root）
                                                            │
                              ┌─────────────────────────────┼──────────────┐
                              │                    ┌────────┴─────────┐    │
                              │                    │   event router   │    │
                              │                    └────────┬─────────┘    │
                              │            ┌─────────┬──────┴──┬─────────┐ │
                              │        SQLite    pfctl     Telegram    nettop │
                              │        (状态)   (封禁)     (中文通知)  (流量) │
                              └──────────────────────────────────────────────┘

  本机 CLI ──> 同一 Unix socket ──> 守护进程
```

- **shell hooks**：sshrc 登录后发 `session.open`，preexec 发 `cmd`，退出时发 `session.close`
- **log stream**：兜底捕获 sftp / scp 等不走 sshrc 的会话
- **Telegram**：长轮询，中文通知，1.5s 合批避免刷屏
- **pf 防火墙**：永久封禁，重启后从 SQLite 自动恢复
- **nettop**：每 30s 采样一次活跃会话的流量

---

## 项目结构

```
ssh-watchdog/
├── pyproject.toml                      # 项目配置、依赖
├── src/ssh_watchdog/
│   ├── cli.py                          # CLI 入口（15 个子命令）
│   ├── daemon.py                       # 守护进程主入口
│   ├── config.py                       # TOML 配置读取
│   ├── db.py                           # SQLite schema + 4 个 repo
│   ├── ipc.py                          # NDJSON 帧编解码
│   ├── socket_server.py                # Unix socket 服务端
│   ├── router.py                       # 事件路由
│   ├── hooks.py                        # shell 钩子（fire-and-forget）
│   ├── actions.py                      # 动作执行器
│   ├── log_stream.py                   # log stream 订阅
│   ├── nettop.py                       # 流量采样
│   ├── telegram_bot.py                 # Telegram bot
│   └── installer.py                    # 安装 / 卸载
├── system/                             # 系统模板文件
├── tests/                              # 49 个测试
└── docs/
    └── superpowers/
        ├── specs/                      # 设计文档
        └── plans/                      # 实施计划
```

---

## 开发

```bash
# 同步依赖
uv sync

# 跑测试
uv run pytest -v

# 格式检查
uv run ruff check src/ tests/

# 类型检查
uv run mypy src/
```

---

## 已知限制

- 仅支持 zsh / bash 命令钩子；fish/csh 只有会话级通知，无命令明细
- sftp / `ssh host cmd` 拿不到命令明细（sshrc 不执行）
- 不抓终端 IO（vim 内容等不记录）
- 命令行里的 token / password 会原样记录到 Telegram（审计本质，不脱敏）

## 设计文档

详见 `docs/superpowers/specs/2026-05-26-ssh-watchdog-design.md`。
