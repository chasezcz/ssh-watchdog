"""Install and uninstall logic using marker-based file manipulation."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

MARKER_START = "# >>> ssh-watchdog"
MARKER_END = "# <<< ssh-watchdog"

MARKER_START = "# >>> ssh-watchdog"
MARKER_END = "# <<< ssh-watchdog"

INSTALL_PATHS = {
    "sshrc": "/etc/ssh/sshrc",
    "zshrc": "/etc/zshrc",
    "bashrc": "/etc/bashrc",
    "sshd_config": "/etc/ssh/sshd_config",
    "pf_conf": "/etc/pf.conf",
    "pf_anchor": "/etc/pf.anchors/ssh-watchdog",
    "plist": "/Library/LaunchDaemons/dev.chase.ssh-watchdog.plist",
    "app_dir": "/opt/ssh-watchdog",
    "config_dir": "/etc/ssh-watchdog",
    "data_dir": "/var/lib/ssh-watchdog",
    "log_dir": "/var/log/ssh-watchdog",
    "config_file": "/etc/ssh-watchdog/config.toml",
    "symlink": "/usr/local/bin/ssh-watchdog",
}


def _append_with_marker(filepath: str, content: str) -> None:
    """Append content wrapped in markers to a file. Removes existing marker block first."""
    path = Path(filepath)
    original = path.read_text() if path.exists() else ""
    # Remove existing marker block
    lines = original.splitlines()
    out_lines = []
    skip = False
    for line in lines:
        if line.strip() == MARKER_START:
            skip = True
            continue
        elif line.strip() == MARKER_END:
            skip = False
            continue
        if not skip:
            out_lines.append(line)

    cleaned = "\n".join(out_lines).rstrip()
    new_content = cleaned + f"\n\n{MARKER_START}\n{content}\n{MARKER_END}\n"
    path.write_text(new_content)


def _remove_marker_block(filepath: str) -> None:
    """Remove the marker block from a file."""
    path = Path(filepath)
    if not path.exists():
        return
    lines = path.read_text().splitlines()
    out_lines = []
    skip = False
    for line in lines:
        if line.strip() == MARKER_START:
            skip = True
            continue
        elif line.strip() == MARKER_END:
            skip = False
            continue
        if not skip:
            out_lines.append(line)
    path.write_text("\n".join(out_lines).rstrip() + "\n")


def install(source_dir: str | None = None) -> None:
    """交互式安装 ssh-watchdog。需要 root 权限。"""
    if os.geteuid() != 0:
        print("安装需要 root 权限，请用 sudo 运行。")
        sys.exit(1)

    project_root = Path(source_dir) if source_dir else Path.cwd()
    system_dir = project_root / "system"
    if not (project_root / "pyproject.toml").exists():
        print(f"错误：{project_root} 不是 ssh-watchdog 项目目录（缺少 pyproject.toml）")
        sys.exit(1)

    # 1. 收集配置
    from ssh_watchdog.config import Config
    try:
        cfg = Config.from_env()
        print(f"从环境变量读取到 bot token: {cfg.bot_token[:10]}...")
    except ValueError:
        token = input("请输入 Telegram bot token: ").strip()
        chat_ids_str = input("请输入允许的 chat_id（逗号分隔）: ").strip()
        chat_ids = [int(x.strip()) for x in chat_ids_str.split(",") if x.strip()]
        cfg = Config(bot_token=token, allowed_chat_ids=chat_ids)

    # 2. 部署项目文件（排除 .venv 和测试，目标目录 uv sync 会重建 venv）
    app_dir = Path(INSTALL_PATHS["app_dir"])
    if app_dir.exists():
        shutil.rmtree(app_dir)
    shutil.copytree(
        project_root, app_dir,
        ignore=shutil.ignore_patterns(
            ".git", ".venv", "__pycache__", "*.pyc", ".env", "tests", ".pytest_cache", ".ruff_cache",
        ),
    )
    subprocess.run(["uv", "sync", "--frozen"], cwd=app_dir, check=True)

    # 2b. 创建全局 symlink，让 ssh-watchdog 在 PATH 中可用
    symlink_path = Path(INSTALL_PATHS["symlink"])
    symlink_target = app_dir / ".venv" / "bin" / "ssh-watchdog"
    symlink_path.parent.mkdir(parents=True, exist_ok=True)
    if symlink_path.is_symlink() or symlink_path.exists():
        symlink_path.unlink()
    symlink_path.symlink_to(symlink_target)

    # 3. 写配置文件
    config_dir = Path(INSTALL_PATHS["config_dir"])
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = Path(INSTALL_PATHS["config_file"])
    config_path.write_text(
        f'[telegram]\nbot_token = "{cfg.bot_token}"\nallowed_chat_ids = {cfg.allowed_chat_ids}\n\n'
        f'[daemon]\nsocket_path = "{cfg.socket_path}"\ndb_path = "{cfg.db_path}"\nlog_path = "{cfg.log_path}"\n'
    )
    config_path.chmod(0o600)

    # 4. 创建运行时目录
    for d in [INSTALL_PATHS["data_dir"], INSTALL_PATHS["log_dir"]]:
        Path(d).mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)

    # 5. 修改系统文件
    sshrc_content = (system_dir / "sshrc.sh").read_text()
    _append_with_marker(INSTALL_PATHS["sshrc"], sshrc_content)

    zshrc_content = (system_dir / "zshrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["zshrc"], zshrc_content)

    bashrc_content = (system_dir / "bashrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["bashrc"], bashrc_content)

    _append_with_marker(INSTALL_PATHS["sshd_config"], "LogLevel VERBOSE")

    # 6. pf 防火墙 anchor
    pf_anchor_content = (system_dir / "ssh-watchdog.pf.anchor").read_text()
    Path(INSTALL_PATHS["pf_anchor"]).parent.mkdir(parents=True, exist_ok=True)
    Path(INSTALL_PATHS["pf_anchor"]).write_text(pf_anchor_content)

    pf_ref = 'anchor "ssh-watchdog"\nload anchor "ssh-watchdog" from "/etc/pf.anchors/ssh-watchdog"'
    _append_with_marker(INSTALL_PATHS["pf_conf"], pf_ref)

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # 7. LaunchDaemon 描述文件
    plist_content = (system_dir / "dev.chase.ssh-watchdog.plist").read_text()
    Path(INSTALL_PATHS["plist"]).write_text(plist_content)

    subprocess.run(["launchctl", "unload", INSTALL_PATHS["plist"]], check=False, capture_output=True)
    subprocess.run(["launchctl", "load", INSTALL_PATHS["plist"]], check=False)
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    print("安装完成！用 ssh-watchdog status 检查状态。")


def uninstall() -> None:
    """卸载 ssh-watchdog。"""
    if os.geteuid() != 0:
        print("卸载需要 root 权限，请用 sudo 运行。")
        sys.exit(1)

    # 停止守护进程
    plist = INSTALL_PATHS["plist"]
    subprocess.run(["launchctl", "unload", plist], check=False, capture_output=True)

    # 移除全局 symlink
    symlink_path = Path(INSTALL_PATHS["symlink"])
    if symlink_path.is_symlink() or symlink_path.exists():
        symlink_path.unlink()

    # 移除 marker 块
    for key in ["sshrc", "zshrc", "bashrc", "sshd_config", "pf_conf"]:
        _remove_marker_block(INSTALL_PATHS[key])

    # 移除系统文件
    for key in ["plist", "pf_anchor"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            p.unlink()

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # 重载 sshd
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    # 删目录
    for key in ["app_dir", "config_dir", "data_dir"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            keep = input(f"删除 {p}？[Y/n] ").strip().lower()
            if keep != "n":
                shutil.rmtree(p)

    print("卸载完成。")
