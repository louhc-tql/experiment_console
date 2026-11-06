#!/usr/bin/env bash
# Install tmux and configure the remote VS Code Linux terminal profile.
set -euo pipefail

terminal_title="tmux"
session_name=""
settings_path="${VSCODE_AGENT_FOLDER:-$HOME/.vscode-server}/data/Machine/settings.json"

usage() {
    cat <<'EOF'
Usage: bash setup_tmux_vscode.sh [options]
  --title NAME       VS Code terminal tab title and profile name (default: tmux)
  --session NAME     Persistent tmux session name (default: derived from title)
  --settings PATH    VS Code settings.json path (default: remote server settings)
  -h, --help         Show this help
EOF
}

while (($#)); do
    case "$1" in
        --title|--session|--settings)
            if (($# < 2)); then
                echo "Missing value for $1" >&2
                exit 2
            fi
            case "$1" in
                --title) terminal_title="$2" ;;
                --session) session_name="$2" ;;
                --settings) settings_path="$2" ;;
            esac
            shift 2
            ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -z "$terminal_title" || "$terminal_title" == *$'\n'* ]]; then
    echo "Title must be nonempty and contain no newlines." >&2
    exit 2
fi
if [[ -n "$session_name" && ! "$session_name" =~ ^[a-zA-Z0-9_-]+$ ]]; then
    echo "Session name must contain only letters, digits, underscores or hyphens." >&2
    exit 2
fi
command -v python3 >/dev/null || { echo "Python 3 is required." >&2; exit 1; }

if ! command -v tmux >/dev/null; then
    command -v apt-get >/dev/null || {
        echo "Automatic tmux installation requires apt-get. Install tmux first on other systems." >&2
        exit 1
    }
    installer=()
    if ((EUID != 0)); then
        command -v sudo >/dev/null || { echo "Installing tmux requires root or sudo." >&2; exit 1; }
        installer=(sudo)
    fi
    "${installer[@]}" apt-get update
    "${installer[@]}" apt-get install -y tmux
fi

python3 - "$terminal_title" "$session_name" "$settings_path" "$(command -v tmux)" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time

title, session, settings_arg, tmux = sys.argv[1:]
session = session or "vscode-" + hashlib.sha256(title.encode()).hexdigest()[:12]
settings = Path(settings_arg).expanduser()
if settings.is_symlink():
    settings = settings.resolve()
original = settings.read_text(encoding="utf-8-sig") if settings.exists() else ""

# VS Code permits comments and trailing commas. Keep strings intact while removing them.
token = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/')
clean = token.sub(lambda match: match[0] if match[0].startswith('"') else " ", original)
clean = re.sub(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])',
               lambda match: match[1] if match[1] is not None else match[2], clean)
try:
    config = json.loads(clean) if clean.strip() else {}
    if not isinstance(config, dict):
        raise ValueError("Settings must be a JSON object")
    profiles = config.setdefault("terminal.integrated.profiles.linux", {})
    if not isinstance(profiles, dict):
        raise ValueError("terminal.integrated.profiles.linux must be an object")
except ValueError as error:
    raise SystemExit(f"Cannot parse {settings}: {error}")

profiles[title] = {
    "path": tmux,
    "args": ["new-session", "-A", "-s", session, "exec /bin/bash --login -i"],
    "overrideName": True,
}
config["terminal.integrated.defaultProfile.linux"] = title
encoded = json.dumps(config, ensure_ascii=False, indent=2) + "\n"


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            os.fchmod(output.fileno(), mode)
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# Preserve existing login initialization and ensure it reaches the interactive bashrc.
home = Path.home()
profile = home / ".bash_profile"
if not profile.exists():
    profile = home / ".bash_login" if (home / ".bash_login").exists() else home / ".profile"
profile = profile.resolve()
text = profile.read_text() if profile.exists() else ""
sources_bashrc = re.search(r'^\s*(?:source|\.)\s+[^\n#]*\.bashrc', text, re.M)
if not sources_bashrc:
    text += '\n# Interactive login shells load Bash user settings.\n'
    text += 'if [ -n "${BASH_VERSION:-}" ] && [ -r "$HOME/.bashrc" ]; then\n'
    text += '    . "$HOME/.bashrc"\nfi\n'
    write_atomic(profile, text)

if original != encoded:
    if settings.exists():
        backup = settings.with_name(settings.name + f".backup-{time.time_ns()}")
        write_atomic(backup, original)
        print(f"Previous settings saved to {backup}")
    write_atomic(settings, encoded)

print(f"Configured VS Code terminal '{title}', tmux session '{session}'.")
print(f"Settings: {settings}")
print(f"Login startup: {profile} loads .bashrc")
print("Open a new VS Code terminal to use this profile.")
PY
