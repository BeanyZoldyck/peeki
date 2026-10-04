import struct

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from peeki.config import Settings
from peeki.server import create_app
from tests.test_pipeline import jpeg


def test_camera_socket_frames_settings_and_authentication():
    app = create_app(Settings(database_url="", xai_key="", device_token="socket-test-token"))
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
