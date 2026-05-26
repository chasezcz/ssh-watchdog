"""Setup and uninstall logic using marker-based file manipulation."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SYSTEM_DIR = PROJECT_ROOT / "system"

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


def setup() -> None:
    """Interactive setup for ssh-watchdog. Requires root privileges."""
    if os.geteuid() != 0:
        print("Installation requires root privileges. Please run with sudo.")
        sys.exit(1)

    # 1. Collect configuration
    from ssh_watchdog.config import Config
    try:
        cfg = Config.from_env()
        print(f"Read bot token from environment: {cfg.bot_token[:10]}...")
    except ValueError:
        token = input("Enter Telegram bot token: ").strip()
        chat_ids_str = input("Enter allowed chat IDs (comma-separated): ").strip()
        chat_ids = [int(x.strip()) for x in chat_ids_str.split(",") if x.strip()]
        cfg = Config(bot_token=token, allowed_chat_ids=chat_ids)

    # 2. Deploy project files
    app_dir = Path(INSTALL_PATHS["app_dir"])
    if app_dir.exists():
        shutil.rmtree(app_dir)
    shutil.copytree(
        PROJECT_ROOT, app_dir,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".env", "tests"),
    )
    subprocess.run(["uv", "sync", "--frozen"], cwd=app_dir, check=True)

    # 3. Write config
    config_dir = Path(INSTALL_PATHS["config_dir"])
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = Path(INSTALL_PATHS["config_file"])
    config_path.write_text(
        f'[telegram]\nbot_token = "{cfg.bot_token}"\nallowed_chat_ids = {cfg.allowed_chat_ids}\n\n'
        f'[daemon]\nsocket_path = "{cfg.socket_path}"\ndb_path = "{cfg.db_path}"\nlog_path = "{cfg.log_path}"\n'
    )
    config_path.chmod(0o600)

    # 4. Create runtime directories
    for d in [INSTALL_PATHS["data_dir"], INSTALL_PATHS["log_dir"]]:
        Path(d).mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)

    # 5. Write system files
    sshrc_content = (SYSTEM_DIR / "sshrc.sh").read_text()
    _append_with_marker(INSTALL_PATHS["sshrc"], sshrc_content)

    zshrc_content = (SYSTEM_DIR / "zshrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["zshrc"], zshrc_content)

    bashrc_content = (SYSTEM_DIR / "bashrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["bashrc"], bashrc_content)

    _append_with_marker(INSTALL_PATHS["sshd_config"], "LogLevel VERBOSE")

    # 6. pf anchor
    pf_anchor_content = (SYSTEM_DIR / "ssh-watchdog.pf.anchor").read_text()
    Path(INSTALL_PATHS["pf_anchor"]).parent.mkdir(parents=True, exist_ok=True)
    Path(INSTALL_PATHS["pf_anchor"]).write_text(pf_anchor_content)

    pf_ref = 'anchor "ssh-watchdog"\nload anchor "ssh-watchdog" from "/etc/pf.anchors/ssh-watchdog"'
    _append_with_marker(INSTALL_PATHS["pf_conf"], pf_ref)

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # 7. LaunchDaemon
    plist_content = (SYSTEM_DIR / "dev.chase.ssh-watchdog.plist").read_text()
    Path(INSTALL_PATHS["plist"]).write_text(plist_content)

    subprocess.run(["launchctl", "bootstrap", "system", INSTALL_PATHS["plist"]], check=False)
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    print("Installation complete! Use ssh-watchdog status to check status.")


def uninstall() -> None:
    """Uninstall ssh-watchdog."""
    if os.geteuid() != 0:
        print("Uninstallation requires root privileges. Please run with sudo.")
        sys.exit(1)

    # Stop daemon
    subprocess.run(["launchctl", "bootout", "system/dev.chase.ssh-watchdog"], check=False)

    # Remove marker blocks
    for key in ["sshrc", "zshrc", "bashrc", "sshd_config", "pf_conf"]:
        _remove_marker_block(INSTALL_PATHS[key])

    # Remove files
    for key in ["plist", "pf_anchor"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            p.unlink()

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # Reload sshd
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    # Remove directories
    for key in ["app_dir", "config_dir", "data_dir"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            keep = input(f"Delete {p}? [y/N] ").strip().lower()
            if keep == "y":
                shutil.rmtree(p)

    print("Uninstall complete.")
