#!/usr/bin/env python3
"""Run Peeki's server, Relay agent, and optional Cloudflare tunnel in one terminal.

Cross-platform (Windows, macOS, Linux); no tmux or separate terminals required.
Each child's output is prefixed with its name. Ctrl+C stops everything.

Examples:
    uv run python scripts/run.py               # server + Relay agent
    uv run python scripts/run.py --tunnel      # server + agent + cloudflared
    uv run python scripts/run.py --agent-only  # agent only (server already up)
    uv run python scripts/run.py --server-only # server only (frontend/API)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build_commands(args: argparse.Namespace) -> dict[str, list[str]]:
    """Return the child processes to run, keyed by a short display name."""
    uv = shutil.which("uv")
    commands: dict[str, list[str]] = {}

    if not args.agent_only:
        base = (
            # peeki.serve adds the hotspot camera listener when its certificate exists.
            [uv, "run", "python", "-m", "peeki.serve"]
            if uv
            else [sys.executable, "-m", "peeki.serve"]
        )
        commands["server"] = [*base, "--host", "127.0.0.1", "--port", str(args.port)]

    if not args.server_only:
        commands["agent"] = (
            [uv, "run", "agent.py"] if uv else [sys.executable, "agent.py"]
        )

    if args.tunnel:
        cloudflared = shutil.which("cloudflared")
        if not cloudflared:
            raise SystemExit(
                "cloudflared is not on PATH. Install it, then re-run with --tunnel "
                "(see README 'Connect peeki.tech')."
            )
        commands["tunnel"] = [cloudflared, "tunnel", "run", args.tunnel_name]

    return commands


async def pump(name: str, stream: asyncio.StreamReader | None) -> None:
    """Copy a child's merged stdout/stderr to this terminal, line by line."""
    if stream is None:
        return
    while True:
        line = await stream.readline()
        if not line:
            break
        print(f"[{name}] {line.decode(errors='replace').rstrip()}", flush=True)


async def wait_for_health(port: int, timeout: float = 45.0) -> bool:
    def check() -> bool:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/healthz", timeout=2
            ) as response:
                return response.status == 200
        except Exception:
            return False

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await loop.run_in_executor(None, check):
            return True
        await asyncio.sleep(0.5)
    return False


def terminate(proc: asyncio.subprocess.Process) -> None:
    """Kill a child and its grandchildren (uv -> python)."""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        # /T kills the whole process tree; /F forces it.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()


async def start(
    name: str,
    command: list[str],
    procs: dict[str, asyncio.subprocess.Process],
    pumps: list[asyncio.Task],
    spawn_kwargs: dict,
) -> asyncio.subprocess.Process:
    print(f"[run] starting {name}: {' '.join(command)}", flush=True)
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(ROOT),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **spawn_kwargs,
    )
    procs[name] = proc
    pumps.append(asyncio.create_task(pump(name, proc.stdout)))
    return proc


async def run(args: argparse.Namespace) -> None:
    if not (ROOT / ".env").exists() and not (ROOT / ".env.local").exists():
        print("[run] warning: no .env/.env.local found; copy them from the working PC.")
    if not (ROOT / "frontend" / "dist").exists():
        print("[run] warning: frontend/dist missing; run 'cd frontend; npm install; npm run build'.")

    commands = build_commands(args)
    if not commands:
        raise SystemExit("Nothing to run.")

    spawn_kwargs: dict = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    procs: dict[str, asyncio.subprocess.Process] = {}
    pumps: list[asyncio.Task] = []

    try:
        if "server" in commands:
            await start("server", commands["server"], procs, pumps, spawn_kwargs)
            print(f"[run] waiting for http://127.0.0.1:{args.port}/healthz ...", flush=True)
            if await wait_for_health(args.port):
                print("[run] server healthy.", flush=True)
            else:
                print("[run] server not healthy yet; continuing anyway.", flush=True)

        for name in ("agent", "tunnel"):
            if name in commands:
                await start(name, commands[name], procs, pumps, spawn_kwargs)

        # Stop as soon as any child exits.
        await asyncio.wait(
            [asyncio.create_task(proc.wait()) for proc in procs.values()],
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        print("[run] stopping ...", flush=True)
        for proc in procs.values():
            terminate(proc)
        for task in pumps:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*pumps, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("PEEKI_PORT", "8000"))
    )
    parser.add_argument(
        "--tunnel", action="store_true", help="also run 'cloudflared tunnel run'"
    )
    parser.add_argument("--tunnel-name", default="peeki")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--agent-only", action="store_true", help="run only agent.py")
    group.add_argument("--server-only", action="store_true", help="run only the server")
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
