import socket
import subprocess
import sys
import time
from pathlib import Path

from scripts.verify import run_verification


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_verify_script_succeeds_end_to_end_against_live_uvicorn(tmp_path):
    port = _free_port()
    db_path = str(tmp_path / "verify_e2e.db")
    repo_root = Path(__file__).resolve().parents[1]

    import os

    env = os.environ.copy()
    env["DATABASE_PATH"] = db_path
    env["PRICE_PROVIDER_MODE"] = "fixed_demo"
    env["DEMO_GOLD_PRICE_PER_GRAM_INR"] = "7500.00"

    log_file_path = tmp_path / "uvicorn_e2e.log"
    with log_file_path.open("wb") as log_file:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=str(repo_root),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            traces = run_verification(f"http://127.0.0.1:{port}", wait_seconds=10.0)
            assert len(traces) >= 6
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            time.sleep(0.1)
