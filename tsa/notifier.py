"""Notifications macOS facultatives, sans shell et sans sortie de subprocess."""

import subprocess


def _chaine(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace(
        "\r", "\\r").replace("\n", "\\n") + '"'


def notifier(titre, message) -> None:
    script = f"display notification {_chaine(message)} with title {_chaine(titre)}"
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass
