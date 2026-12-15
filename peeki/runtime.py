import asyncio
import contextlib
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from peeki.brain import respond
from peeki.db import Database, public, utcnow
from peeki.snapshots import thumbnail
from peeki.tool_args import validate
from peeki.vision import Claude, Frame, decode_jpeg, difference

# Every job kind whose payload can quote an observation or alert the owner about one.
ALERT_KINDS = ("notify", "call")

log = logging.getLogger("peeki")


def timestamp(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("A timezone offset is required for time filters")
    return parsed.astimezone(timezone.utc)


class Runtime:
    def __init__(self, settings):
        self.settings = settings
        self.db = Database(settings)
        self.llm = Claude(settings)
        self.frame = None
        self.previous = None
        self.previous_description = ""
        self.last_analysis = 0.0
        self.last_attempt = 0.0
        self.live_until = 0.0
        self.camera_enabled = True
        self.snapshots_enabled = False
        self.last_housekeeping = 0.0
        self.sensors = {"rfid": False, "sonar": False}
        self.device_link = None
        self.proximity = None
        # A close approach analyzes the next fresh frame without waiting for the gate.
        self.urgent_since = None
        self.last_tap = None
        self.processing = False
        self.last_error = ""
        self.received_frames = 0
        self.last_heartbeat = None
        self.agent_seen = None
        self.revision = 0
        self.privacy_epoch = 0
        self.camera_lock = asyncio.Lock()
        self.memory_lock = asyncio.Lock()
        self.chat_locks = defaultdict(asyncio.Lock)
        self.worker = None
        self.last_telemetry = 0.0
        self.device_commands = set()
        self.torch_commands = {}
        self.last_torch = -10.0
        self.torch_suppress_until = 0.0

    def flash_light(self, request_id, duration_ms=300):
        command_id = str(uuid5(NAMESPACE_URL, f"peeki:torch:{request_id}"))
        if command_id in self.torch_commands:
            command = self.torch_commands[command_id]
            if command["status"] == "queued" and command["expires_at"] <= time.time():
                command["status"] = "expired"
            return self.torch_commands[command_id].copy()
        now = time.monotonic()
        if not self.device_commands:
            return {"status": "offline", "error": "Camera socket is offline; no flash queued"}
        if now - self.last_torch < 3:
            return {"status": "cooldown", "error": "Torch cooldown is three seconds"}
        command = {
            "type": "flash",
            "command_id": command_id,
            "duration_ms": duration_ms,
            "expires_at": time.time() + 3,
            "status": "queued",
        }
        self.torch_commands[command_id] = command
        while len(self.torch_commands) > 128:
            del self.torch_commands[next(iter(self.torch_commands))]
        self.last_torch = now
        for queue in self.device_commands:
            queue.put_nowait(command.copy())
        return command.copy()

    def acknowledge_torch(self, message):
        command = self.torch_commands.get(message.get("command_id"))
        if not command or command["status"] != "queued":
            return
        status = message.get("status")
        if status not in {"started", "cooldown", "expired", "duplicate"}:
            return
        command["status"] = status
        if status == "started":
            # Ignore the induced lighting change, including auto-exposure settling.
            self.torch_suppress_until = time.monotonic() + 2

    async def start(self):
        await self.connect_db()
        self.worker = asyncio.create_task(self.run())

    async def connect_db(self):
        try:
            await self.db.open()
            if self.db.pool:
                self.camera_enabled = await self.db.pool.fetchval(
                    "SELECT camera_enabled FROM devices WHERE id=$1", self.settings.device_id
                )
                self.privacy_epoch = await self.db.pool.fetchval(
                    "SELECT memory_epoch FROM devices WHERE id=$1", self.settings.device_id
                )
                self.snapshots_enabled = await self.db.pool.fetchval(
                    "SELECT snapshots_enabled FROM devices WHERE id=$1", self.settings.device_id
                )
        except Exception as exc:
            log.warning("Database startup failed (%s)", type(exc).__name__)
            await self.db.close()
            self.db.pool = None
            self.db.error = "Neon connection failed; check the server configuration"

    async def close(self):
        if self.worker:
            self.worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.worker
        await self.llm.close()
        await self.db.close()

    def status(self):
        now = utcnow()
        age = (now - self.frame.received_at).total_seconds() if self.frame else None
        connected = bool(self.last_heartbeat and (now - self.last_heartbeat).total_seconds() < 35)
        state = (
            "thinking"
            if self.processing
            else "watching"
            if connected and self.camera_enabled
            else "idle"
        )
        return {
            "device_id": self.settings.device_id,
            "device_name": self.settings.device_name,
            "owner_name": self.settings.owner_name,
            "timezone": self.settings.timezone,
            "connected": connected,
            "camera_enabled": self.camera_enabled,
            "frame_age_s": round(age, 1) if age is not None else None,
            "observed_at": self.frame.observed_at if self.frame else None,
            "resolution": f"{self.frame.width} × {self.frame.height}" if self.frame else None,
            "frames_received": self.received_frames,
            "state": state,
            "database_connected": self.db.pool is not None,
            "database_error": self.db.error,
            "vision_configured": bool(self.settings.anthropic_key),
            "relay_connected": bool(
                self.agent_seen and (now - self.agent_seen).total_seconds() < 30
            ),
            "last_error": self.last_error,
            "revision": self.revision,
            "recording": False,
            "snapshots_enabled": self.snapshots_enabled,
            "snapshot_hours": self.settings.snapshot_hours,
            "sensors": self.sensors,
            "device_link": self.device_link if connected else None,
            "proximity": self.sensor_context(max_age=None),
            "last_tap": self.last_tap,
            "memory_policy": (
                f"General visual logs · snapshots expire after {self.settings.snapshot_hours:g} h"
                if self.snapshots_enabled
                else "General visual logs · no clips or images saved"
            ),
        }

    def device_config(self):
        return {
            "camera_enabled": self.camera_enabled,
            "live": time.monotonic() < self.live_until,
            "min_upload_ms": 250 if time.monotonic() < self.live_until else 1200,
            "refresh_ms": 15000,
            "diff_threshold": self.settings.diff_threshold,
            "near_cm": self.settings.near_cm,
            "vflip": self.settings.camera_vflip,
            "hmirror": self.settings.camera_hmirror,
            "server_time": utcnow().isoformat(),
            "server_unix": time.time(),
        }

    def sensor_context(self, max_age=30):
        if not self.proximity:
            return None
        age = (utcnow() - self.proximity["at"]).total_seconds()
        if max_age is not None and age > max_age:
            return None
        return {
            "ultrasonic_near": self.proximity["near"],
            "distance_cm": self.proximity["distance_cm"],
            "seconds_ago": round(age, 1),
        }

    async def device_event(self, message):
        kind = message.get("type")
        if kind == "hello":
            self.sensors = {"rfid": bool(message.get("rfid")), "sonar": bool(message.get("sonar"))}
            if message.get("link") in ("local", "cloud"):
                self.device_link = message["link"]
        elif kind == "proximity":
            distance = message.get("distance_cm")
            if not isinstance(distance, (int, float)):
                return
            near = bool(message.get("near"))
            self.sensors["sonar"] = True
            self.proximity = {"near": near, "distance_cm": round(distance), "at": utcnow()}
            if near and self.camera_enabled:
                self.urgent_since = utcnow()
                self.live_until = max(self.live_until, time.monotonic() + 5)
            self.revision += 1
        elif kind == "rfid":
            uid = str(message.get("uid", "")).upper()
            if re.fullmatch(r"[0-9A-F]{2,20}", uid):
                self.sensors["rfid"] = True
                await self.rfid_tap(uid)

    async def rfid_tap(self, uid):
        pool = self.db.ready()
        device = self.settings.device_id
        action = await pool.fetchval(
            "SELECT action FROM rfid_tags WHERE uid=$1 AND device_id=$2", uid, device
        )
        now, tap_id = utcnow(), uuid4()
        self.last_tap = {"uid": uid, "action": action or "unknown", "at": now}
        self.revision += 1
        if action == "camera":
            # The privacy card acts at once; the message about it follows.
            result = await self.execute(
                "set_camera", {"enabled": not self.camera_enabled}, f"rfid:{tap_id}"
            )
            await self.db.enqueue(
                "tap",
                f"tap:{tap_id}",
                {"tap": "camera", "uid": uid, "camera_enabled": result["camera_enabled"]},
            )
        elif action == "away":
            away_since = await pool.fetchval("SELECT away_since FROM devices WHERE id=$1", device)
            await pool.execute(
                "UPDATE devices SET away_since=$2 WHERE id=$1", device, None if away_since else now
            )
            if away_since is None:
                await self.db.enqueue("tap", f"tap:{tap_id}", {"tap": "leaving", "uid": uid})
            else:
                await self.db.enqueue(
                    "digest",
                    f"digest:home:{tap_id}",
                    {
                        "start": away_since.isoformat(),
                        "end": now.isoformat(),
                        "scheduled": False,
                        "welcome_home": True,
                    },
                )
        else:
            # One question per unknown card per ten minutes, however often it is tapped.
            await self.db.enqueue(
                "tap", f"tap:unknown:{uid}:{int(time.time() // 600)}", {"tap": "unknown", "uid": uid}
            )

    async def heartbeat(self, metadata=None):
        self.last_heartbeat = utcnow()
        if self.db.pool and time.monotonic() - self.last_telemetry > 10:
            self.last_telemetry = time.monotonic()
            try:
                await self.db.pool.execute(
                    "UPDATE devices SET last_seen_at=$2, metadata=$3 WHERE id=$1",
                    self.settings.device_id,
                    self.last_heartbeat,
                    metadata or {},
                )
            except Exception as exc:
                # Telemetry is optional: a Neon or uplink outage must not drop the camera.
                log.warning("Device telemetry not saved (%s)", type(exc).__name__)
        return self.device_config()

    async def ingest(self, jpeg, boot_id, sequence, captured_at=None):
        if not self.camera_enabled:
            return self.device_config()
        thumb, width, height = await asyncio.to_thread(decode_jpeg, jpeg)
        now = utcnow()
        key = f"{boot_id}:{sequence}"
        if self.frame and self.frame.key == key:
            return self.device_config()
        if self.frame and self.frame.key.split(":")[0] == boot_id:
            previous_sequence = int(self.frame.key.split(":")[-1])
            if sequence < previous_sequence:
                return self.device_config()
        observed_at = timestamp(captured_at) if captured_at else now
        clock_source = "device" if captured_at else "server"
        if abs((now - observed_at).total_seconds()) > 60:
            observed_at, clock_source = now, "server_clock_fallback"
        # Capture can be disabled while JPEG decoding yields to another request.
        if self.camera_enabled:
            self.frame = Frame(jpeg, key, observed_at, now, thumb, width, height, clock_source)
            self.received_frames += 1
        await self.heartbeat()
        return self.device_config()

    async def run(self):
        while True:
            try:
                if self.db.pool is None:
                    await asyncio.sleep(10)
                    await self.connect_db()
                    continue
                if time.monotonic() - self.last_housekeeping >= 60:
                    await self.housekeeping()
                frame = self.frame
                if self.urgent_since and (utcnow() - self.urgent_since).total_seconds() > 10:
                    self.urgent_since = None
                urgent = bool(
                    self.urgent_since
                    and frame
                    and frame.received_at >= self.urgent_since
                    and time.monotonic() - self.last_attempt >= 1
                )
                if (
                    self.camera_enabled
                    and frame
                    and self.settings.anthropic_key
                    and time.monotonic() >= self.torch_suppress_until
                    and (utcnow() - frame.received_at).total_seconds() < 35
                    and (
                        urgent
                        or time.monotonic() - self.last_attempt >= self.settings.inference_interval
                    )
                    and (not self.previous or frame.key != self.previous.key)
                ):
                    changed = difference(
                        self.previous.thumbnail if self.previous else None, frame.thumbnail
                    )
                    if (
                        urgent
                        or changed >= self.settings.diff_threshold
                        or time.monotonic() - self.last_analysis >= self.settings.refresh_interval
                    ):
                        self.urgent_since = None
                        await self.analyze(frame)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"Visual logging failed ({type(exc).__name__}); retrying"
                log.warning("Visual logging failed (%s)", type(exc).__name__)
                await asyncio.sleep(5)
            await asyncio.sleep(0.5)

    async def housekeeping(self):
        self.last_housekeeping = time.monotonic()
        pool = self.db.ready()
        await pool.execute("DELETE FROM snapshots WHERE expires_at <= now()")
        if not self.settings.digest_time:
            return
        now = datetime.now(ZoneInfo(self.settings.timezone))
        hour, minute = (int(part) for part in self.settings.digest_time.split(":"))
        if (now.hour, now.minute) < (hour, minute):
            return
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # The date in the dedupe key sends at most one scheduled recap per local day.
        await self.db.enqueue(
            "digest",
            f"digest:{start.date().isoformat()}",
            {"start": start.isoformat(), "end": now.isoformat(), "scheduled": True},
        )

    async def snapshot(self, observation_id):
        return await self.db.ready().fetchval(
            """SELECT s.jpeg FROM snapshots s JOIN observations o ON o.id=s.observation_id
            WHERE s.observation_id=$1 AND o.device_id=$2 AND s.expires_at > now()""",
            observation_id,
            self.settings.device_id,
        )

    async def analyze(self, frame, question=None):
        async with self.camera_lock:
            self.db.ready()
            if not self.camera_enabled or not self.frame:
                raise RuntimeError("Camera capture is paused or its frame was cleared")
            if question:
                # A monitor analysis may have held the lock while Identify waited.
                frame = self.frame
                if (utcnow() - frame.received_at).total_seconds() > 5:
                    raise RuntimeError("The current camera frame is stale; please try again")
            epoch = self.privacy_epoch
            self.processing = True
            self.last_attempt = time.monotonic()
            started = time.monotonic()
            prior = self.previous
            if prior and (frame.observed_at - prior.observed_at).total_seconds() > 90:
                prior = None
            if prior and prior.key == frame.key:
                prior = None
            watches = [w for w in await self.db.watches() if w["enabled"]] if not question else []
            try:
                result, usage = await self.llm.observe(
                    frame, prior, self.previous_description, watches, question, self.sensor_context()
                )
                if epoch != self.privacy_epoch or not self.camera_enabled:
                    raise RuntimeError(
                        "Analysis discarded because capture or memory policy changed"
                    )
                observation_id = uuid4()
                flash_requests = []
                picture = (
                    await asyncio.to_thread(thumbnail, frame.jpeg)
                    if self.snapshots_enabled
                    else None
                )
                async with self.db.pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            """INSERT INTO observations(id, device_id, frame_key, kind, observed_at,
                            received_at, previous_observed_at, description, change_description, model, metadata)
                            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                            observation_id,
                            self.settings.device_id,
                            frame.key,
                            "identify" if question else "general",
                            frame.observed_at,
                            frame.received_at,
                            prior.observed_at if prior else None,
                            result.description,
                            result.change_description,
                            self.settings.vision_model,
                            {
                                "clock_source": frame.clock_source,
                                "elapsed_seconds": (
                                    frame.observed_at - prior.observed_at
                                ).total_seconds()
                                if prior
                                else None,
                                "prompt_version": 1,
                            },
                        )
                        # Snapshots may have been switched off while this frame was analyzed.
                        if picture and not self.snapshots_enabled:
                            picture = None
                        if picture:
                            await conn.execute(
                                "INSERT INTO snapshots(observation_id,jpeg,expires_at) VALUES($1,$2,$3)",
                                observation_id,
                                picture,
                                utcnow() + timedelta(hours=self.settings.snapshot_hours),
                            )
                        # Recheck enabled state inside the transaction: a paused watch cannot send a late alert.
                        valid_ids = {str(w["id"]) for w in watches}
                        for match in result.watches:
                            if match.watch_id not in valid_ids:
                                continue
                            watch = await conn.fetchrow(
                                "SELECT * FROM watches WHERE id=$1 FOR UPDATE", UUID(match.watch_id)
                            )
                            if not watch or not watch["enabled"]:
                                continue
                            # A match from the last five minutes survives a restart without a
                            # repeat alert; an older one re-arms the watch.
                            active = (
                                watch["active"]
                                and watch["last_matched_at"] is not None
                                and (frame.observed_at - watch["last_matched_at"]).total_seconds()
                                < 300
                            )
                            # A condition already true when the watch is made has no visible
                            # start, so its first sighting alerts too.
                            if (match.event_detected or match.condition_present) and not active:
                                alert = {
                                    "observation_id": str(observation_id),
                                    "watch_id": str(watch["id"]),
                                    "instruction": watch["instruction"],
                                    "description": result.description,
                                    "change_description": result.change_description,
                                    "observed_at": frame.observed_at.isoformat(),
                                    "snapshot": picture is not None,
                                    "call_me": watch["call_me"],
                                }
                                await self.db.enqueue(
                                    "notify", f"watch:{watch['id']}:{frame.key}", alert, conn
                                )
                                if watch["call_me"]:
                                    await self.db.enqueue(
                                        "call", f"call:{watch['id']}:{frame.key}", alert, conn
                                    )
                                if watch["flash_light"]:
                                    flash_requests.append(f"watch:{watch['id']}:{frame.key}")
                            if match.condition_present is not None:
                                await conn.execute(
                                    "UPDATE watches SET active=$2,last_matched_at=CASE WHEN $2 THEN $3::timestamptz ELSE NULL END WHERE id=$1",
                                    watch["id"],
                                    match.condition_present,
                                    frame.observed_at,
                                )
                        await self.record_run(conn, frame, started, "ok", usage)
                # Only trigger hardware after the observation/watch transaction commits.
                for flash_request in flash_requests:
                    self.flash_light(flash_request)
                if not question:
                    self.previous, self.previous_description = frame, result.description
                    self.last_analysis = time.monotonic()
                self.last_error = ""
                self.revision += 1
                return {
                    "observation_id": str(observation_id),
                    "observed_at": frame.observed_at,
                    "description": result.description,
                    "change_description": result.change_description,
                    "has_snapshot": picture is not None,
                }
            except Exception:
                with contextlib.suppress(Exception):
                    await self.record_run(self.db.pool, frame, started, "failed", {})
                raise
            finally:
                self.processing = False

    async def record_run(self, conn, frame, started, outcome, usage):
        await conn.execute(
            """INSERT INTO inference_runs(id,device_id,frame_key,observed_at,model,latency_ms,outcome,usage)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8)""",
            uuid4(),
            self.settings.device_id,
            frame.key,
            frame.observed_at,
            self.settings.vision_model,
            int((time.monotonic() - started) * 1000),
            outcome,
            usage,
        )

    async def execute(self, name, args, request_id="portal"):
        args = validate(name, args)
        if name == "get_status":
            return self.status()
        if name == "flash_light":
            return self.flash_light(request_id, args["duration_ms"])
        pool = self.db.ready()
        if name == "search_observations":
            start, end = timestamp(args.get("start")), timestamp(args.get("end"))
            if start and end and start >= end:
                raise ValueError("start must precede end")
            rows = await self.db.search(
                args.get("query", ""),
                start,
                end,
                args.get("limit", 50),
                timestamp(args.get("before")),
            )
            return {
                "observations": rows,
                "count": len(rows),
                "order": "newest first",
                "next_before": rows[-1]["observed_at"] if rows else None,
                "coverage": "Change-sampled frames, not continuous recording. Gaps are unobserved; absence of a log is not proof of absence.",
            }
        if name == "list_watches":
            return await self.db.watches()
        if name == "create_watch":
            instruction = str(args["instruction"]).strip()
            if not 1 <= len(instruction) <= 2000:
                raise ValueError("Watch instruction must be 1–2000 characters")
            watch_id = uuid5(NAMESPACE_URL, f"peeki:{request_id}:watch:{instruction.lower()}")
            keywords = args.get("keywords", [])
            if (
                not isinstance(keywords, list)
                or len(keywords) > 20
                or any(not isinstance(k, str) or len(k) > 120 for k in keywords)
            ):
                raise ValueError("Provide at most 20 short keywords")
            await pool.execute(
                """INSERT INTO watches(id,device_id,instruction,keywords,flash_light,call_me)
                VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(id) DO NOTHING""",
                watch_id,
                self.settings.device_id,
                instruction,
                keywords,
                args["flash_light"],
                args["call_me"],
            )
            self.revision += 1
            return public(await pool.fetchrow("SELECT * FROM watches WHERE id=$1", watch_id))
        if name == "set_watch":
            if not isinstance(args["enabled"], bool):
                raise ValueError("enabled must be boolean")
            row = await pool.fetchrow(
                "UPDATE watches SET enabled=$2,active=false WHERE id=$1 AND device_id=$3 RETURNING *",
                UUID(args["watch_id"]),
                args["enabled"],
                self.settings.device_id,
            )
            if not row:
                raise ValueError("Watch not found")
            if not args["enabled"]:
                await pool.execute(
                    "UPDATE jobs SET status='cancelled' WHERE kind = ANY($2) AND payload->>'watch_id'=$1 AND status IN ('pending','running')",
                    args["watch_id"],
                    list(ALERT_KINDS),
                )
            self.revision += 1
            return dict(row)
        if name == "get_current_view":
            if not self.camera_enabled:
                raise RuntimeError("Camera capture is paused")
            self.live_until = time.monotonic() + 20
            for _ in range(24):
                if self.frame and (utcnow() - self.frame.received_at).total_seconds() <= 3:
                    return await self.analyze(self.frame, str(args["question"])[:2000])
                await asyncio.sleep(0.5)
            raise RuntimeError("No fresh camera frame arrived; Peeki may be offline")
        if name == "save_observation":
            row = await pool.fetchrow(
                "UPDATE observations SET saved=true WHERE id=$1 AND device_id=$2 RETURNING *",
                UUID(args["observation_id"]),
                self.settings.device_id,
            )
            if not row:
                raise ValueError("Memory not found")
            self.revision += 1
            return {"saved": dict(row), "retained": "text only; no image or clip"}
        if name == "set_camera":
            if not isinstance(args["enabled"], bool):
                raise ValueError("enabled must be boolean")
            # Signal in-flight inference immediately, then await its completion.
            self.camera_enabled = args["enabled"]
            self.privacy_epoch = await pool.fetchval(
                "UPDATE devices SET memory_epoch=memory_epoch+1 WHERE id=$1 RETURNING memory_epoch",
                self.settings.device_id,
            )
            camera_epoch = self.privacy_epoch
            async with self.camera_lock:
                await pool.execute(
                    "UPDATE devices SET camera_enabled=$2 WHERE id=$1",
                    self.settings.device_id,
                    args["enabled"],
                )
                self.frame = self.previous = None
                self.previous_description = ""
                if not self.camera_enabled:
                    await pool.execute(
                        "UPDATE jobs SET status='cancelled' WHERE kind = ANY($1) AND status IN ('pending','running')",
                        list(ALERT_KINDS),
                    )
            self.revision += 1
            return {**self.status(), "privacy_epoch": camera_epoch}
        if name == "forget_observations":
            start, end = timestamp(args["start"]), timestamp(args["end"])
            if not start or not end or start >= end:
                raise ValueError("Provide a valid start and end time with timezone offsets")
            self.privacy_epoch = await pool.fetchval(
                "UPDATE devices SET memory_epoch=memory_epoch+1 WHERE id=$1 RETURNING memory_epoch",
                self.settings.device_id,
            )
            async with self.camera_lock:
                async with self.memory_lock, pool.acquire() as conn:
                    async with conn.transaction():
                        deleted = await conn.fetch(
                            "DELETE FROM observations WHERE device_id=$1 AND observed_at >= $2 AND observed_at < $3 RETURNING id",
                            self.settings.device_id,
                            start,
                            end,
                        )
                        await conn.execute(
                            "DELETE FROM inference_runs WHERE device_id=$1 AND observed_at >= $2 AND observed_at < $3",
                            self.settings.device_id,
                            start,
                            end,
                        )
                        # Scrub content-bearing contexts to prevent forgotten memories resurfacing.
                        await conn.execute("DELETE FROM conversations")
                        await conn.execute(
                            "UPDATE jobs SET payload='{}',result=NULL,status='cancelled' WHERE kind = ANY($1)",
                            [*ALERT_KINDS, "digest"],
                        )
                        await conn.execute(
                            """UPDATE jobs SET payload='{}',result=NULL,status='cancelled'
                            WHERE kind='relay' AND dedupe_key != $1""",
                            f"relay:{request_id}",
                        )
                        await conn.execute(
                            "INSERT INTO privacy_events(id,device_id,kind,deleted_count) VALUES($1,$2,'forget',$3)",
                            uuid4(),
                            self.settings.device_id,
                            len(deleted),
                        )
                self.frame = self.previous = None
                self.previous_description = ""
                self.revision += 1
            return {
                "deleted": len(deleted),
                "conversation_context_cleared": True,
                "privacy_epoch": self.privacy_epoch,
                "relay_messages": "Already-sent Relay messages are not deleted",
            }
        if name == "set_snapshots":
            self.snapshots_enabled = args["enabled"]
            await pool.execute(
                "UPDATE devices SET snapshots_enabled=$2 WHERE id=$1",
                self.settings.device_id,
                args["enabled"],
            )
            deleted = 0
            if not args["enabled"]:
                deleted = len(
                    await pool.fetch(
                        """DELETE FROM snapshots s USING observations o
                        WHERE o.id=s.observation_id AND o.device_id=$1 RETURNING s.observation_id""",
                        self.settings.device_id,
                    )
                )
            self.revision += 1
            return {
                "snapshots_enabled": args["enabled"],
                "retention_hours": self.settings.snapshot_hours,
                "pictures_deleted": deleted,
            }
        if name == "call_owner":
            job = await self.db.enqueue(
                "call",
                f"call:request:{request_id}",
                {"reason": args["reason"], "requested_at": utcnow().isoformat()},
            )
            return {
                "status": "queued" if job else "already_requested",
                "note": "The Relay agent rings the owner; queued does not mean answered.",
            }
        if name == "send_digest":
            now = datetime.now(ZoneInfo(self.settings.timezone))
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            job = await self.db.enqueue(
                "digest",
                f"digest:request:{request_id}",
                {"start": start.isoformat(), "end": now.isoformat(), "scheduled": False},
            )
            return {"status": "queued" if job else "already_requested"}
        if name == "set_rfid_tag":
            uid = args["uid"].upper()
            if args["action"] == "none":
                await pool.execute(
                    "DELETE FROM rfid_tags WHERE uid=$1 AND device_id=$2", uid, self.settings.device_id
                )
            else:
                await pool.execute(
                    """INSERT INTO rfid_tags(uid,device_id,action) VALUES($1,$2,$3)
                    ON CONFLICT(uid) DO UPDATE SET action=$3""",
                    uid,
                    self.settings.device_id,
                    args["action"],
                )
            self.revision += 1
            return {"uid": uid, "action": args["action"]}
        if name == "send_photo":
            raise ValueError("Photos can only be sent from the Relay chat")
        raise ValueError(f"Unknown tool: {name}")

    async def store_turn(self, chat_id, request_id, role, content, privacy_epoch):
        async with self.memory_lock:
            if privacy_epoch != self.privacy_epoch:
                raise RuntimeError(
                    "Memory changed while this reply was being composed; please retry"
                )
            await self.db.turn(chat_id, request_id, role, content)

    async def chat(self, chat_id, request_id, text):
        async with self.chat_locks[chat_id]:
            pool = self.db.ready()
            cached = await pool.fetchval(
                "SELECT content FROM conversations WHERE chat_id=$1 AND request_id=$2 AND role='assistant'",
                chat_id,
                request_id,
            )
            if cached:
                return cached
            history = await self.db.history(chat_id)
            epoch = self.privacy_epoch
            await self.store_turn(chat_id, request_id, "user", text, epoch)

            async def execute(name, args):
                nonlocal epoch
                result = await self.execute(name, args, request_id)
                if name in ("forget_observations", "set_camera"):
                    epoch = result["privacy_epoch"]
                return result

            answer = await respond(self.llm, execute, history, text, self.settings.timezone)
            await self.store_turn(chat_id, request_id, "assistant", answer, epoch)
            return answer
