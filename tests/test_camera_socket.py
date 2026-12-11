import struct
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from peeki.config import Settings
from peeki.runtime import Runtime
from peeki.server import create_app
from peeki.tool_args import validate
from tests.test_pipeline import jpeg


def test_camera_socket_frames_settings_and_authentication():
    app = create_app(Settings(database_url="", anthropic_key="", device_token="socket-test-token"))
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/device/socket"):
                pass
        headers = {"Authorization": "Bearer socket-test-token", "X-Boot-Id": "socket-test"}
        with client.websocket_connect("/api/device/socket", headers=headers) as socket:
            assert socket.receive_json()["camera_enabled"]
            image = jpeg()
            for sequence in range(1, 5):
                socket.send_bytes(struct.pack("<III", len(image), sequence, 0) + image)
                assert socket.receive_json()["camera_enabled"]
            assert app.state.runtime.received_frames == 4
            assert app.state.runtime.frame.key == "socket-test:4"
            socket.send_text("heartbeat")
            assert socket.receive_json()["refresh_ms"] == 15000
        with client.websocket_connect("/api/device/socket", headers=headers) as socket:
            socket.receive_json()
            socket.send_bytes(struct.pack("<III", 999, 5, 0) + b"bad")
            with pytest.raises(WebSocketDisconnect):
                socket.receive_json()


def test_camera_stays_connected_when_the_database_is_unreachable():
    import socket as sockets

    app = create_app(Settings(database_url="", anthropic_key="", device_token="socket-test-token"))

    class Unreachable:
        async def execute(self, *args):
            raise sockets.gaierror(-3, "Temporary failure in name resolution")

    with TestClient(app) as client:
        app.state.runtime.db.pool = Unreachable()
        headers = {"Authorization": "Bearer socket-test-token", "X-Boot-Id": "offline-db"}
        with client.websocket_connect("/api/device/socket", headers=headers) as socket:
            socket.receive_json()
            image = jpeg()
            for sequence in range(1, 4):
                app.state.runtime.last_telemetry = 0  # Force the telemetry write each time.
                socket.send_bytes(struct.pack("<III", len(image), sequence, 0) + image)
                assert socket.receive_json()["camera_enabled"]
            socket.send_text("heartbeat")
            assert socket.receive_json()["camera_enabled"]
        assert app.state.runtime.received_frames == 3
        app.state.runtime.db.pool = None


def test_torch_validation_expiry_cooldown_and_deduplication():
    runtime = Runtime(Settings(database_url="", anthropic_key=""))
    assert runtime.flash_light("offline")["status"] == "offline"
    import asyncio

    queue = asyncio.Queue()
    runtime.device_commands.add(queue)
    command = runtime.flash_light("request", 300)
    assert command["status"] == "queued"
    assert queue.get_nowait()["command_id"] == command["command_id"]
    assert runtime.flash_light("request") == command
    assert queue.empty()
    assert runtime.flash_light("other")["status"] == "cooldown"
    runtime.torch_commands[command["command_id"]]["expires_at"] = time.time() - 1
    assert runtime.flash_light("request")["status"] == "expired"
    assert queue.empty()  # Expired requests never replay.
    runtime.last_torch -= 3
    command = runtime.flash_light("ack-request")
    queue.get_nowait()
    runtime.acknowledge_torch({"command_id": command["command_id"], "status": "started"})
    assert runtime.flash_light("ack-request")["status"] == "started"
    assert runtime.torch_suppress_until > time.monotonic()
    assert validate("create_watch", {"instruction": "Person enters"})["flash_light"] is False
    for value in (0, 501, True, "300"):
        with pytest.raises(ValueError):
            validate("flash_light", {"duration_ms": value})


def test_torch_push_while_camera_idle_and_acknowledgement():
    app = create_app(
        Settings(database_url="", anthropic_key="", device_token="device", agent_token="agent")
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/device/socket",
            headers={
                "Authorization": "Bearer device",
                "X-Boot-Id": "torch-test",
            },
        ) as socket:
            socket.receive_json()
            response = client.post(
                "/internal/tools",
                headers={"Authorization": "Bearer agent"},
                json={"name": "flash_light", "arguments": {}, "request_id": "flash-test"},
            )
            assert response.status_code == 200
            command = socket.receive_json()
            assert command["type"] == "flash"
            assert command["duration_ms"] == 300
            assert time.time() < command["expires_at"] <= time.time() + 3
            socket.send_json(
                {"type": "flash_ack", "command_id": command["command_id"], "status": "started"}
            )
            socket.receive_json()
            assert app.state.runtime.torch_commands[command["command_id"]]["status"] == "started"
        assert not app.state.runtime.device_commands
