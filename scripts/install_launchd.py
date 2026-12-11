"""Install the native macOS LaunchAgent for the Riton RAG worker."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path


def main():
    if sys.platform != "darwin":
        raise SystemExit("This installer is for macOS. Run `uv run python -m app.worker` elsewhere.")
    root = Path(__file__).resolve().parents[1]
    agent_dir = Path.home() / "Library" / "LaunchAgents"
    log_dir = Path.home() / "Library" / "Logs" / "Riton"
    agent_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    target = agent_dir / "com.riton.rag-worker.plist"
    label = "com.riton.rag-worker"
    # Use the project venv directly; no shell activation or PATH dependency.
    python = root / ".venv" / "bin" / "python"
    if not python.is_file():
        raise SystemExit("Run `uv sync --python 3.12 --extra dev` in the project first.")
    data = {
        "Label": label,
        "ProgramArguments": [str(python), "-m", "app.worker"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(log_dir / "worker.out.log"),
        "StandardErrorPath": str(log_dir / "worker.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }
    with target.open("wb") as handle:
        plistlib.dump(data, handle)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], check=False, capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    subprocess.run(["launchctl", "kickstart", "-k", f"{domain}/{label}"], check=True)
    print(f"Installed {target}")
    print(f"To stop: launchctl bootout {domain}/{label}")


if __name__ == "__main__":
    main()
