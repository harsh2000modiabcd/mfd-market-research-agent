"""One-command launcher for the MFD Research & Content dashboard.

    python app.py              # install missing packages, start http://localhost:8000, open the browser
    python app.py --no-browser # same, without opening a browser
    python app.py --demo       # force demo mode (sample AI outputs, live news feeds)

If no API key is configured for the selected provider, the app starts in DEMO mode automatically:
news/AMFI data are fetched live, AI steps return built-in sample outputs, and everything is stored
in a separate sandbox so your real data is never mixed with samples.
"""
from __future__ import annotations

import argparse
import importlib.util
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8000
URL = f"http://localhost:{PORT}"
REQUIRED_MODULES = ["fastapi", "uvicorn", "dotenv", "google.genai", "anthropic", "langgraph", "qdrant_client",
                    "fastembed", "feedparser", "httpx", "pydantic", "markdown"]


def ensure_requirements() -> None:
    missing = [m for m in REQUIRED_MODULES if _missing_submodule(m)]
    if not missing:
        return
    print(f"Installing missing packages ({', '.join(missing)}) — first run can take a few minutes…", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                           "-r", str(ROOT / "requirements.txt")])


def _missing_submodule(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is None
    except ModuleNotFoundError:
        return True


def decide_mode(force_demo: bool) -> bool:
    """Returns True for demo mode. Must run before mfd_agent is imported (config reads env at import)."""
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    provider = os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini"
    key_var = "ANTHROPIC_API_KEY" if provider == "anthropic" else "GEMINI_API_KEY"
    demo = force_demo or not os.getenv(key_var, "").strip()
    if demo:
        base = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "mfd_agent" / "demo"
        os.environ["MFD_DEMO"] = "1"
        os.environ.setdefault("MFD_DATA_DIR", str(base))
        os.environ.setdefault("MFD_OUTPUT_DIR", str(ROOT / "outputs" / "demo"))
        reason = "--demo flag" if force_demo else f"{key_var} is not set in .env"
        print(f"\n  DEMO MODE ({reason}): live news feeds, sample AI outputs, sandbox data.\n"
              f"  Add {key_var} to .env and restart for live AI content.\n", flush=True)
    else:
        os.environ.pop("MFD_DEMO", None)
        print(f"\n  LIVE MODE: provider {provider}\n", flush=True)
    return demo


def port_in_use() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def open_browser_when_ready() -> None:
    for _ in range(120):
        if port_in_use():
            webbrowser.open(URL)
            return
        time.sleep(0.5)


def configure_logging() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("mfd_agent").setLevel(logging.INFO)
    logging.getLogger("google_genai._api_client").setLevel(logging.INFO)  # surfaces retry/backoff to the job log
    for noisy in ("httpx", "httpcore", "google_genai.models", "fastembed", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--demo", action="store_true", help="force demo mode")
    args = ap.parse_args()

    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    if port_in_use():
        print(f"Something is already running on port {PORT} — opening {URL}", flush=True)
        if not args.no_browser:
            webbrowser.open(URL)
        return

    ensure_requirements()
    decide_mode(args.demo)
    configure_logging()

    import uvicorn
    from mfd_agent.web.server import app

    if not args.no_browser:
        threading.Thread(target=open_browser_when_ready, daemon=True).start()
    print(f"  Dashboard: {URL}   (Ctrl+C to stop)\n", flush=True)
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
