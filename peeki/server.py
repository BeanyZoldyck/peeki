import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import struct
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

import asyncpg
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from peeki import snapshots
from peeki.config import ROOT, Settings
from peeki.db import HAS_SNAPSHOT, utcnow
from peeki.runtime import Runtime, timestamp


class Login(BaseModel):
    password: str = Field(max_length=256)


class WaitlistSignup(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    consent: Literal[True]
    website: str = Field(default="", max_length=500)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        value = value.strip().lower()
        local, separator, domain = value.rpartition("@")
        labels = domain.split(".")
        if (
            not separator
            or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", local)
            or local.startswith(".")
            or local.endswith(".")
            or ".." in local
            or len(domain) > 253
            or len(labels) < 2
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            )
            or not re.fullmatch(r"[a-z]{2,63}", labels[-1])
        ):
            raise ValueError("Enter a valid email address")
        return value


class Chat(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    request_id: UUID


class ToolCall(BaseModel):
    name: str = Field(max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)
    request_id: str = Field(max_length=200)


class Turn(BaseModel):
    chat_id: str = Field(max_length=200)
    request_id: str = Field(max_length=200)
    role: Literal["user", "assistant"]
    content: str = Field(max_length=24000)
    privacy_epoch: int


class JobUpdate(BaseModel):
    lease_token: UUID
    action: Literal["renew", "complete", "retry", "check"]
    result: dict | None = None
    error: str = Field(default="", max_length=500)


def session_token(password, expires=None):
    expires = expires or int(time.time()) + 86400 * 7
    signature = hmac.new(password.encode(), str(expires).encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{signature}"


def valid_session(token, password):
    if not password or not token:
        return False
    try:
        expires = int(token.split(".")[0])
        return expires > time.time() and hmac.compare_digest(
            token, session_token(password, expires)
        )
    except (ValueError, TypeError):
        return False


def create_app(settings=None):
    settings = settings or Settings()
    runtime = Runtime(settings)

    @asynccontextmanager
    async def lifespan(app):
        await runtime.start()
        yield
        await runtime.close()

    app = FastAPI(title="Peeki", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.runtime = runtime
    # A bounded, process-local throttle for the public form. Do not trust
    # forwarded IP headers or retain visitor IPs behind the local tunnel.
    signup_attempts = deque(maxlen=30)

    def bearer(request, expected):
        if not expected:
            raise HTTPException(503, "This access token is not configured on the server")
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not secrets.compare_digest(token, expected):
            raise HTTPException(401, "Invalid access token")

    async def owner(request: Request):
        if not valid_session(request.cookies.get("peeki_session"), settings.portal_password):
            raise HTTPException(401, "Unlock your Peeki portal first")

    async def agent(request: Request):
        bearer(request, settings.agent_token)

    async def device(request: Request):
        bearer(request, settings.device_token)

    @app.middleware("http")
    async def headers(request, call_next):
        # The hotspot listener exists for the camera only; the portal stays behind peeki.tech.
        server = request.scope.get("server")
        if server and server[1] == settings.local_port and not (
            request.url.path.startswith("/api/device/") or request.url.path == "/healthz"
        ):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        # The public portal uses Secure cookies. Local HTTP remains available
        # for development and the camera; public HTTP must not serve the app.
        if request.url.hostname == "peeki.tech" and (
            request.headers.get("x-forwarded-proto", request.url.scheme) == "http"
        ):
            return RedirectResponse(str(request.url.replace(scheme="https")), status_code=307)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            if urlparse(origin).netloc != request.headers.get("host"):
                return JSONResponse(
                    {"detail": "Cross-origin writes are not allowed"}, status_code=403
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith(("/api", "/internal")):
            # Snapshot routes choose their own caching; everything else stays uncached.
            response.headers.setdefault("Cache-Control", "no-store")
        elif response.headers.get("content-type", "").startswith("text/html"):
            # The SPA shell must not be cached, or a returning visitor keeps the
            # old hashed bundle (and the retired mascot) until the cache expires.
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(RuntimeError)
    async def runtime_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/healthz")
    async def health():
        return {"server": "ok", "database": runtime.db.pool is not None}

    @app.get("/api/session")
    async def session(request: Request):
        return {
            "authenticated": valid_session(
                request.cookies.get("peeki_session"), settings.portal_password
            ),
            "configured": bool(settings.portal_password),
        }

    @app.post("/api/waitlist")
    async def join_waitlist(body: WaitlistSignup):
        now = time.monotonic()
        while signup_attempts and signup_attempts[0] <= now - 60:
            signup_attempts.popleft()
        if len(signup_attempts) >= 30:
            raise HTTPException(429, "Please try again in a minute.", headers={"Retry-After": "60"})
        signup_attempts.append(now)
        if body.website:
            return {"ok": True}
        if runtime.db.pool is None:
            raise HTTPException(503, "Signups are temporarily unavailable. Please try again soon.")
        try:
            await runtime.db.ready().execute(
                "INSERT INTO waitlist_signups(email) VALUES($1) ON CONFLICT(email) DO NOTHING",
                body.email,
            )
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            # Never expose/log emails, SQL, or provider exception payloads.
            logging.getLogger(__name__).warning("Waitlist persistence unavailable")
            raise HTTPException(
                503, "Signups are temporarily unavailable. Please try again soon."
            ) from None
        # Identical response for new and existing addresses prevents enumeration.
        return {"ok": True}

    @app.post("/api/session")
    async def login(body: Login, request: Request, response: Response):
        if not settings.portal_password:
            raise HTTPException(
                503, "Set PEEKI_PORTAL_PASSWORD in .env.local and restart the server"
            )
        if not secrets.compare_digest(body.password, settings.portal_password):
            await asyncio.sleep(1)
            raise HTTPException(401, "That password didn't match")
        secure = (
            request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        )
        response.set_cookie(
            "peeki_session",
            session_token(settings.portal_password),
            httponly=True,
            secure=secure,
            samesite="strict",
            max_age=86400 * 7,
        )
        return {"authenticated": True}

    @app.delete("/api/session")
    async def logout(response: Response):
        response.delete_cookie("peeki_session")
        return {"authenticated": False}

    @app.get("/api/status", dependencies=[Depends(owner)])
    async def status():
        return runtime.status()

    @app.get("/api/dashboard", dependencies=[Depends(owner)])
    async def dashboard():
        result = {
            "status": runtime.status(),
            "watches": [],
            "observations": [],
            "messages": [],
            "stats": {"memories": 0, "watches": 0, "notifications": 0},
            "notifications": [],
        }
        if runtime.db.pool:
            pool = runtime.db.pool
            result["watches"] = await runtime.db.watches()
            result["observations"] = await runtime.db.search(limit=8)
            result["messages"] = await runtime.db.history("portal")
            result["stats"] = {
                "memories": await pool.fetchval(
                    "SELECT count(*) FROM observations WHERE device_id=$1", settings.device_id
                ),
                "watches": sum(w["enabled"] for w in result["watches"]),
                "notifications": await pool.fetchval(
                    "SELECT count(*) FROM jobs WHERE kind='notify' AND status='done'"
                ),
            }
            result["notifications"] = [
                dict(r)
                for r in await pool.fetch(
                    "SELECT id,status,created_at,error,payload,result FROM jobs WHERE kind='notify' ORDER BY created_at DESC LIMIT 8"
                )
            ]
        return result

    @app.get("/api/observations", dependencies=[Depends(owner)])
    async def observations(
        query: str = "", start: str | None = None, end: str | None = None, before: str | None = None
    ):
        if len(query) > 500:
            raise HTTPException(422, "Search query is too long")
        return await runtime.db.search(
            query, timestamp(start), timestamp(end), 100, timestamp(before)
        )

    @app.post("/api/chat", dependencies=[Depends(owner)])
    async def chat(body: Chat):
        try:
            answer = await runtime.chat("portal", str(body.request_id), body.text)
            return {"reply": answer}
        except (RuntimeError, ValueError):
            raise
        except Exception as exc:
            logging.getLogger("peeki").warning("Chat failed (%s)", type(exc).__name__)
            raise HTTPException(
                502, "Peeki couldn't finish this request. Your message is saved; please retry."
            ) from exc

    @app.get("/api/observations/{observation_id}", dependencies=[Depends(owner)])
    async def observation_detail(observation_id: UUID):
        row = await runtime.db.ready().fetchrow(
            f"SELECT *, {HAS_SNAPSHOT} FROM observations o WHERE id=$1 AND device_id=$2",
            observation_id,
            settings.device_id,
        )
        if not row:
            raise HTTPException(404, "This memory no longer exists")
        return dict(row)

    async def snapshot_response(observation_id):
        jpeg = await runtime.snapshot(observation_id)
        if not jpeg:
            raise HTTPException(404, "This picture expired or was never kept")
        # A picture never changes. Relay's in-chat thumbnails need a cacheable image;
        # with no-store only a tap's full-screen viewer loaded it.
        return Response(
            jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"}
        )

    @app.api_route(
        "/api/observations/{observation_id}/snapshot.jpg",
        methods=["GET", "HEAD"],
        dependencies=[Depends(owner)],
    )
    async def owner_snapshot(observation_id: UUID):
        return await snapshot_response(observation_id)

    # Image loaders often probe a link with HEAD before fetching it.
    @app.api_route("/api/snapshots/{observation_id}.jpg", methods=["GET", "HEAD"])
    async def signed_snapshot(observation_id: UUID, expires: int = 0, signature: str = ""):
        # Relay fetches card images without a session, so the link is signed and expiring.
        if not snapshots.valid(settings.agent_token, observation_id, expires, signature):
            raise HTTPException(404, "This picture link expired")
        return await snapshot_response(observation_id)

    @app.post("/api/tools", dependencies=[Depends(owner)])
    async def owner_tool(body: ToolCall):
        return await runtime.execute(body.name, body.arguments, body.request_id)

    @app.post("/api/device/heartbeat", dependencies=[Depends(device)])
    async def heartbeat():
        return await runtime.heartbeat()

    @app.post("/api/device/frames", dependencies=[Depends(device)])
    async def frame(request: Request):
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 1_000_000:
                raise HTTPException(413, "JPEG exceeds 1 MB")
        boot = request.headers.get("x-boot-id", "")
        if not boot or len(boot) > 80 or ":" in boot:
            raise HTTPException(422, "Provide an X-Boot-Id without colons")
        sequence = int(request.headers.get("x-frame-sequence", "-1"))
        if sequence < 0:
            raise HTTPException(422, "Provide a nonnegative X-Frame-Sequence")
        return await runtime.ingest(
            bytes(data), boot, sequence, request.headers.get("x-captured-at")
        )

    @app.websocket("/api/device/socket")
    async def camera_socket(websocket: WebSocket):
        token = websocket.headers.get("authorization", "").removeprefix("Bearer ")
        boot = websocket.headers.get("x-boot-id", "")
        if (
            not settings.device_token
            or not secrets.compare_digest(token, settings.device_token)
            or not boot
            or len(boot) > 80
            or ":" in boot
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = asyncio.Queue()
        send_lock = asyncio.Lock()
        runtime.device_commands.add(queue)

        async def send(payload):
            async with send_lock:
                await websocket.send_json(payload)

        async def commands():
            while True:
                command = await queue.get()
                if command["expires_at"] <= time.time():
                    runtime.acknowledge_torch({**command, "status": "expired"})
                    continue
                await send(command)

        await send(runtime.device_config())
        sender = asyncio.create_task(commands())
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                packet = message.get("bytes")
                if packet is not None:
                    if len(packet) < 12 or len(packet) > 1_000_012:
                        await websocket.close(code=1009)
                        break
                    length, sequence, captured = struct.unpack_from("<III", packet)
                    if length != len(packet) - 12:
                        await websocket.close(code=1008)
                        break
                    captured_at = (
                        datetime.fromtimestamp(captured, timezone.utc).isoformat()
                        if captured > 1700000000
                        else None
                    )
                    await runtime.ingest(packet[12:], boot, sequence, captured_at)
                else:
                    text = message.get("text", "")
                    if text.startswith("{"):
                        ack = json.loads(text)
                        if isinstance(ack, dict) and ack.get("type") == "flash_ack":
                            runtime.acknowledge_torch(ack)
                        elif isinstance(ack, dict) and ack.get("type") in (
                            "hello",
                            "proximity",
                            "rfid",
                        ):
                            # A sensor problem must not drop the camera's socket.
                            try:
                                await runtime.device_event(ack)
                            except Exception as exc:
                                logging.getLogger("peeki").warning(
                                    "Sensor event failed (%s)", type(exc).__name__
                                )
                    else:
                        await runtime.heartbeat()
                await send(runtime.device_config())
        except WebSocketDisconnect:
            pass
        except ValueError:
            await websocket.close(code=1008)
        finally:
            runtime.device_commands.discard(queue)
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await sender

    async def latest_frame(max_age=None):
        runtime.live_until = time.monotonic() + 20
        if not runtime.frame or not runtime.camera_enabled:
            raise HTTPException(404, "Waiting for a camera frame")
        if max_age is not None and (utcnow() - runtime.frame.received_at).total_seconds() > max_age:
            raise HTTPException(404, "Camera frame is stale")
        return Response(
            runtime.frame.jpeg,
            media_type="image/jpeg",
            headers={
                "X-Observed-At": runtime.frame.observed_at.isoformat(),
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/camera/latest.jpg", dependencies=[Depends(owner)])
    async def owner_frame():
        return await latest_frame()

    @app.get("/internal/camera/latest.jpg", dependencies=[Depends(agent)])
    async def agent_frame():
        return await latest_frame()

    @app.get("/internal/camera/call.jpg", dependencies=[Depends(agent)])
    async def call_frame():
        # Never pass a paused or disconnected camera's old image off as live.
        return await latest_frame(max_age=3)

    @app.get("/api/camera/stream", dependencies=[Depends(owner)])
    async def stream(request: Request):
        async def generate():
            last = None
            while not await request.is_disconnected():
                runtime.live_until = time.monotonic() + 10
                frame = runtime.frame
                if frame and frame.key != last and runtime.camera_enabled:
                    last = frame.key
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(frame.jpeg)).encode()
                        + b"\r\n\r\n"
                        + frame.jpeg
                        + b"\r\n"
                    )
                await asyncio.sleep(0.025)

        return StreamingResponse(
            generate(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/events", dependencies=[Depends(owner)])
    async def events(request: Request):
        async def generate():
            while not await request.is_disconnected():
                yield "data: " + json.dumps(jsonable_encoder(runtime.status())) + "\n\n"
                await asyncio.sleep(2)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/internal/tools", dependencies=[Depends(agent)])
    async def agent_tool(body: ToolCall):
        return await runtime.execute(body.name, body.arguments, body.request_id)

    @app.get("/internal/history", dependencies=[Depends(agent)])
    async def history(chat_id: str, request_id: str = ""):
        pool = runtime.db.ready()
        return {
            "history": await runtime.db.history(chat_id),
            "cached_reply": await pool.fetchval(
                "SELECT content FROM conversations WHERE chat_id=$1 AND request_id=$2 AND role='assistant'",
                chat_id,
                request_id,
            ),
            "timezone": settings.timezone,
            "privacy_epoch": runtime.privacy_epoch,
        }

    @app.post("/internal/turn", dependencies=[Depends(agent)])
    async def turn(body: Turn):
        await runtime.store_turn(
            body.chat_id, body.request_id, body.role, body.content, body.privacy_epoch
        )
        return {"ok": True}

    @app.post("/internal/relay/events", dependencies=[Depends(agent)])
    async def relay_event(request: Request):
        data = await request.body()
        if len(data) > 1_000_000:
            raise HTTPException(413, "Event too large")
        event = json.loads(data)
        if not event.get("event_id") or not event.get("event_type"):
            raise HTTPException(422, "Missing Relay envelope fields")
        await runtime.db.enqueue("relay", f"relay:{event['event_id']}", event)
        return {"accepted": True}

    @app.post("/internal/jobs/claim", dependencies=[Depends(agent)])
    async def claim():
        runtime.agent_seen = utcnow()
        return {"job": await runtime.db.claim()}

    @app.post("/internal/jobs/{job_id}", dependencies=[Depends(agent)])
    async def update_job(job_id: UUID, body: JobUpdate):
        runtime.agent_seen = utcnow()
        pool = runtime.db.ready()
        row = await pool.fetchrow(
            "SELECT * FROM jobs WHERE id=$1 AND lease_token=$2 AND status='running' AND lease_until > now()",
            job_id,
            body.lease_token,
        )
        if not row:
            raise HTTPException(409, "Job lease lost or job cancelled")
        if body.action == "renew":
            await pool.execute(
                "UPDATE jobs SET lease_until=now()+interval '3 minutes' WHERE id=$1 AND lease_token=$2 AND status='running'",
                job_id,
                body.lease_token,
            )
        elif body.action == "complete":
            await pool.execute(
                "UPDATE jobs SET status='done',result=$3,completed_at=now(),lease_until=NULL WHERE id=$1 AND lease_token=$2 AND status='running'",
                job_id,
                body.lease_token,
                body.result,
            )
        elif body.action == "retry":
            await pool.execute(
                """UPDATE jobs SET status=CASE WHEN attempts>=8 THEN 'failed' ELSE 'pending' END,
                error=$3,available_at=now()+($4 * interval '1 second'),lease_until=NULL
                WHERE id=$1 AND lease_token=$2 AND status='running'""",
                job_id,
                body.lease_token,
                body.error,
                min(300, 2 ** row["attempts"]),
            )
        return {"ok": True}

    @app.get("/media/{name}")
    async def media(name: str):
        allowed = {
            "mascot.png": ROOT / "mascot.png",
            "listening.mp4": ROOT / "loops/peeki_listening_loop.mp4",
            "talking.mp4": ROOT / "loops/peeki_talking_loop.mp4",
            "poster.png": ROOT / "loops/listening_first.png",
        }
        if name not in allowed or not allowed[name].is_file():
            raise HTTPException(404)
        return FileResponse(allowed[name])

    dist = ROOT / "frontend/dist"
    if dist.is_dir():
        @app.get("/peeki", include_in_schema=False)
        @app.get("/peeki/", include_in_schema=False)
        async def portal_page():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=dist, html=True), name="portal")
    else:

        @app.get("/")
        async def unbuilt():
            return {"setup": "Build the portal: cd frontend && npm install && npm run build"}

    return app


app = create_app()
