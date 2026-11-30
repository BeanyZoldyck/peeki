import os
from uuid import uuid4

import asyncpg
import pytest

from peeki.config import Settings
from peeki.runtime import Runtime


@pytest.fixture
async def settings():
    url = os.getenv("PEEKI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set PEEKI_TEST_DATABASE_URL to isolated local Postgres for integration tests")
    # Do not create test databases on a remotely hosted/production Neon connection.
    from urllib.parse import urlparse

    if urlparse(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("Tests require isolated local Postgres")
    admin = await asyncpg.connect(url)
    name = "peeki_test_" + uuid4().hex
    await admin.execute(f'CREATE DATABASE "{name}"')
    parsed = urlparse(url)
    test_url = parsed._replace(path="/" + name).geturl()
    yield Settings(
        database_url=test_url,
        anthropic_key="",
        portal_password="test-owner-password",
        device_token="test-device-token",
        agent_token="test-agent-token",
    )
    await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    await admin.close()


@pytest.fixture
async def runtime(settings):
    instance = Runtime(settings)
    await instance.connect_db()
    yield instance
    await instance.close()
