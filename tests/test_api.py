import httpx

from peeki.server import create_app
from tests.test_pipeline import jpeg


async def test_owner_device_and_agent_boundaries(settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/api/dashboard")).status_code == 401
            assert (await client.post("/internal/jobs/claim")).status_code == 401
            assert (await client.get("/.env")).status_code == 404
            login = await client.post("/api/session", json={"password": settings.portal_password})
            assert login.status_code == 200
            assert "HttpOnly" in login.headers["set-cookie"]
            dashboard = await client.get("/api/dashboard")
            assert dashboard.json()["status"]["database_connected"]
            assert dashboard.json()["observations"] == []
            rejected = await client.post(
                "/api/tools",
                headers={"origin": "https://evil.example"},
                json={
                    "name": "set_camera",
                    "arguments": {"enabled": False},
                    "request_id": "cross-origin",
                },
            )
            assert rejected.status_code == 403
            frame = await client.post(
                "/api/device/frames",
                content=jpeg(),
                headers={
                    "Authorization": f"Bearer {settings.device_token}",
                    "X-Boot-Id": "api-test",
                    "X-Frame-Sequence": "1",
                    "Content-Type": "image/jpeg",
                },
            )
            assert frame.status_code == 200
            assert (await client.get("/api/camera/latest.jpg")).headers[
                "content-type"
            ] == "image/jpeg"
            event = {"event_id": "evt-1", "event_type": "message.received", "data": {}}
            headers = {"Authorization": f"Bearer {settings.agent_token}"}
            await client.post("/internal/relay/events", json=event, headers=headers)
            await client.post("/internal/relay/events", json=event, headers=headers)
            job = (await client.post("/internal/jobs/claim", headers=headers)).json()["job"]
            assert job["payload"]["event_id"] == "evt-1"
            done = await client.post(
                f"/internal/jobs/{job['id']}",
                headers=headers,
                json={
                    "lease_token": job["lease_token"],
                    "action": "complete",
                    "result": {"ok": True},
                },
            )
            assert done.status_code == 200
            assert (await client.post("/internal/jobs/claim", headers=headers)).json()[
                "job"
            ] is None
            assert (
                await client.post(
                    f"/internal/jobs/{job['id']}",
                    headers=headers,
                    json={"lease_token": job["lease_token"], "action": "check"},
                )
            ).status_code == 409
