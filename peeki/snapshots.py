"""Opt-in, expiring JPEG thumbnails attached to observations.

Relay rich cards need a public https image, so the agent links a signed URL that
stops working when it expires or when the thumbnail itself is deleted.
"""

import hashlib
import hmac
import io
import time
from datetime import datetime

from PIL import Image


def thumbnail(jpeg, size=480):
    with Image.open(io.BytesIO(jpeg)) as image:
        image = image.convert("RGB")
        image.thumbnail((size, size))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=70, optimize=True)
        return out.getvalue()


def signature(secret, observation_id, expires):
    message = f"peeki:snapshot:{observation_id}:{expires}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signed_url(settings, observation_id, observed_at):
    # Derived from the memory, not the clock, so a retried Relay send has an identical body.
    expires = int(datetime.fromisoformat(observed_at).timestamp() + settings.snapshot_hours * 3600)
    sig = signature(settings.agent_token, observation_id, expires)
    return (
        f"{settings.public_url.rstrip('/')}/api/snapshots/{observation_id}.jpg"
        f"?expires={expires}&signature={sig}"
    )


def valid(secret, observation_id, expires, sig):
    if not secret or not sig or expires < time.time():
        return False
    return hmac.compare_digest(sig, signature(secret, observation_id, expires))
