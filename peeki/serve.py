"""Serve Peeki: the main app, plus a device-only TLS listener for the hotspot camera.

The main listener stays on loopback behind Cloudflare. Once scripts/local_tls.py has
made a certificate, a second listener on PEEKI_LOCAL_PORT lets a camera on this
laptop's hotspot connect directly, so its frames skip the uplink round trip.
Run: uv run python -m peeki.serve --host 127.0.0.1 --port 8000
"""

import argparse
import asyncio
import contextlib
import logging
import signal

import uvicorn

from peeki.config import Settings

log = logging.getLogger("peeki")


class Server(uvicorn.Server):
    # Both listeners share one process, so main() owns signal handling.
    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def main(host, port):
    settings = Settings()
    # Live streams and the camera socket never close on their own; without a limit a
    # restart waits for systemd's 90 s kill, leaving the camera nowhere to reconnect.
    main_server = Server(
        uvicorn.Config("peeki.server:app", host=host, port=port, timeout_graceful_shutdown=5)
    )
    servers = [main_server]
    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError):  # Windows has no loop signal handlers.
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, lambda: [setattr(s, "should_exit", True) for s in servers])
    tasks = [asyncio.create_task(main_server.serve())]
    cert, key = settings.local_tls_dir / "cert.pem", settings.local_tls_dir / "key.pem"
    if cert.is_file() and key.is_file():
        # The local listener shares the app, so wait for the main lifespan to start it.
        while not main_server.started and not tasks[0].done():
            await asyncio.sleep(0.1)
        local = Server(
            uvicorn.Config(
                "peeki.server:app",
                host="0.0.0.0",
                port=settings.local_port,
                ssl_certfile=cert,
                ssl_keyfile=key,
                lifespan="off",
                timeout_graceful_shutdown=5,
                access_log=False,
                log_config=None,
            )
        )
        servers.append(local)
        tasks.append(asyncio.create_task(local.serve()))
        log.warning("Hotspot camera listener on port %d (device routes only)", settings.local_port)
    else:
        log.warning("No local TLS certificate; cameras connect through peeki.tech only")
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    asyncio.run(main(args.host, args.port))
