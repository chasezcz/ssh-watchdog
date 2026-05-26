# CLAUDE.md — SSH Watchdog

macOS SSH 登录监控 + Telegram bot 中文通知 + 反向控制服务。Python 3.12+，uv 管理依赖。

## 常用命令

```bash
uv sync                                    # 同步依赖
uv run pytest -v                           # 跑全部测试（49 个，~0.2s）
uv run ssh-watchdog --help                 # 查看 CLI 帮助
uv run ssh-watchdog status                 # 查看守护进程状态
sudo uv run ssh-watchdog install           # 安装到系统（需要 sudo）
sudo uv run ssh-watchdog uninstall         # 卸载
```

## 架构

单一 asyncio 守护进程，以 root 运行（LaunchDaemon），通过 Unix domain socket 接收事件：

```
shell hooks ─> Unix socket ─> daemon (root)
                                  │
                        ┌─────────┼──────────┐
                        │    event router    │
                        └─┬───┬───┬────┬─────┘
                       SQLite pf  Telegram nettop
```

- `hooks.py`：sshrc 登录后发 `session.open`，preexec 发 `cmd`，退出时发 `session.close`（fire-and-forget，绝不阻塞 shell）
- `router.py`：按帧 `kind` 分发：hook 帧写库+推通知，admin 帧执行动作并返回响应
- `socket_server.py`：Unix socket 服务端，NDJSON 行协议，端口权限 `0660 root:staff`（CLI 免 sudo）
- `actions.py`：封禁走 `pfctl`，杀连接走 `os.kill(SIGHUP)`，关 sshd 走 `systemsetup`（带 `launchctl` fallback）
- `telegram_bot.py`：长轮询，中文通知，InlineKeyboard，1.5s 命令合批
- `log_stream.py`：订阅 `log stream --predicate 'process == "sshd"'`，兜底 sftp/非交互会话
- `nettop.py`：每 30s 采样活跃会话流量
- `db.py`：SQLite WAL 模式，4 张表（sessions / commands / bans / meta）

## 关键文件

| 文件 | 职责 |
|------|------|
| `src/ssh_watchdog/cli.py` | CLI 入口，argparse 15 个子命令 |
| `src/ssh_watchdog/daemon.py` | 守护进程主入口，组装所有组件 |
| `src/ssh_watchdog/router.py` | 事件路由核心逻辑 |
| `src/ssh_watchdog/telegram_bot.py` | Telegram bot（最大文件，~360 行） |
| `src/ssh_watchdog/db.py` | 数据层 + 4 个 repo |
| `src/ssh_watchdog/actions.py` | 系统动作（pfctl/kill/systemsetup） |
| `src/ssh_watchdog/installer.py` | marker 方式安装/卸载 |
| `system/` | sshrc/zshrc/bashrc/plist/pf 模板 |
| `.env` | 本地 token（gitignore，install 时拷到 `/etc/ssh-watchdog/config.toml`） |

## 代码规范

- Python 3.12+，类型注解，dataclass 用于简单结构
- 全部 async（asyncio），外部命令一律 `subprocess.run([...], shell=False)`
- IP 参数必须经过 `ipaddress.ip_address()` 校验
- shell hooks 里所有异常静默吞掉（绝不阻塞用户登录或命令执行）
- Telegram 通知全部用中文
- 标记系统文件用 `# >>> ssh-watchdog` / `# <<< ssh-watchdog` marker

## 测试

```bash
uv run pytest -v                              # 全部
uv run pytest tests/test_db.py -v             # 单个文件
uv run pytest tests/test_actions.py -v        # 单个文件
uv run pytest tests/integration/ -v           # 集成测试
```

- 集成测试用真实 Unix socket（`/tmp` 下），monkeypatch 所有系统调用
- pytest 配置了 `asyncio_mode = "auto"`，async fixture 直接用 `@pytest.fixture`

## 部署路径

| 路径 | 内容 |
|------|------|
| `/opt/ssh-watchdog/` | 项目副本 + `.venv` |
| `/etc/ssh-watchdog/config.toml` | 配置（0600） |
| `/var/lib/ssh-watchdog/state.db` | SQLite（0600） |
| `/var/log/ssh-watchdog/daemon.log` | 日志 |
| `/var/run/ssh-watchdog.sock` | IPC socket（0660 root:staff） |
| `/Library/LaunchDaemons/dev.chase.ssh-watchdog.plist` | LaunchDaemon |

## 注意事项

- `pyproject.toml` 里依赖是 `python-telegram-bot>=21` 和 `aiosqlite>=0.20`
- macOS 26 没有 `pam_exec.so`，所以用 sshrc + log stream 而非 PAM hook
- `systemsetup -setremotelogin` 偶发要求 GUI 授权，已写 launchctl fallback
- sshd `LogLevel VERBOSE` 用于捕获 `Transferred:` 行统计流量，install 时自动开启
- 封禁写入 pf 表 `ssh-watchdog/ssh_bans`，daemon 启动时从 SQLite 自动恢复
