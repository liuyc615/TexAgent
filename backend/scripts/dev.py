"""Local launcher. Run from backend with python -m scripts.dev."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
API = "http://127.0.0.1:8011/api/v1/health/"
WEB = "http://127.0.0.1:5173/api/v1/health/"
RELOAD = 75


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def endpoint(url):
    with build_opener(ProxyHandler({})).open(url, timeout=3) as response:
        return json.load(response)


def preflight():
    from redis import Redis
    from sqlalchemy import text
    from app.db.session import engine, settings

    if settings.app_env != "development":
        raise SystemExit("The development launcher requires APP_ENV=development")
    with engine.connect() as conn:
        conn.execute(text("SELECT 1 FROM demo_batches LIMIT 1"))
    engine.dispose()
    with Redis.from_url(settings.celery_broker_url, socket_connect_timeout=3, socket_timeout=3) as client:
        client.ping()


def busy():
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.db.models import EvalRun, AiRun
    from app.services.eval_jobs import ACTIVE

    with SessionLocal() as db:
        return bool(db.scalar(select(EvalRun.id).where(EvalRun.status.in_(ACTIVE)).limit(1))
                    or db.scalar(select(AiRun.id).where(AiRun.state == "running").limit(1)))


def check_syntax():
    for path in (ROOT / "backend/app").rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")


async def serve():
    import uvicorn
    from app.main import app
    from app.services.eval_center import BUILD, workspace_hash

    if workspace_hash() != BUILD:
        return RELOAD
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8011))
    task = asyncio.create_task(server.serve())
    restarting = False
    last = None
    while not task.done():
        await asyncio.sleep(1)
        try:
            current = await asyncio.to_thread(workspace_hash)
            app.state.reload_pending = current != BUILD
            if current != BUILD and current == last and not await asyncio.to_thread(busy):
                await asyncio.to_thread(check_syntax)
                if not server.should_exit:
                    restarting = True
                    server.should_exit = True
                break
            last = current
        except Exception as exc:
            print("Reload deferred:", type(exc).__name__, flush=True)
    await task
    return RELOAD if restarting else 0


def start_api():
    # Only app sources are copied. Never copy backend/.env, models or the database.
    with TemporaryDirectory(prefix=".texagent-dev-", dir=ROOT) as folder:
        target = Path(folder) / "app"
        source = ROOT / "backend/app"
        for path in source.rglob("*.py"):
            dest = target / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            compile(data, str(path), "exec")
            dest.write_bytes(data)
        sys.path.insert(0, folder)
        os.environ["TEXAGENT_MANAGED_DEV"] = "1"
        return asyncio.run(serve())


def wait_ready(process, base):
    for _ in range(120):
        if process and process.poll() is not None:
            break
        try:
            if endpoint(base + "ready")["status"] == "ready":
                return endpoint(base + "version")
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Service did not become ready at {base}")


def main():
    preflight()
    api = web = None
    reuse = listening(8011)
    if reuse:
        try:
            managed = endpoint(API + "version").get("managed")
        except (OSError, ValueError):
            managed = False
        if not managed:
            raise SystemExit("Port 8011 is occupied by an unmanaged API. Stop it before npm run dev.")
    try:
        while True:
            if not reuse:
                api = subprocess.Popen([sys.executable, "-m", "scripts.dev", "--api"])
            version = wait_ready(api, API)
            if not listening(5173) and web is None:
                web = subprocess.Popen([shutil.which("node"), "node_modules/vite/bin/vite.js"],
                                       cwd=ROOT, env={**os.environ, "TEXAGENT_API_TARGET": "http://127.0.0.1:8011"})
            proxy = wait_ready(web, WEB)
            if (version["build"], version["started_at"]) != (proxy["build"], proxy["started_at"]):
                raise RuntimeError("Port 5173 is proxying a different API")
            print("TexAgent http://127.0.0.1:5173/  build", version["build"][:12], flush=True)
            if reuse and not web:
                return
            if reuse:
                return web.wait()
            if api.wait() != RELOAD:
                return api.returncode
            print("Reloading backend/app ...", flush=True)
    finally:
        for process in (web, api):
            if process and process.poll() is None:
                process.terminate()
                process.wait()


if __name__ == "__main__":
    sys.exit(start_api() if "--api" in sys.argv else main())
