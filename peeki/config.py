import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
load_dotenv(ROOT / ".env.local", override=True)


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("NEON_DATABASE_URL", ""))
    anthropic_key: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    model: str = field(default_factory=lambda: os.getenv("PEEKI_MODEL", "claude-sonnet-5-5"))
    vision_model: str = field(
        default_factory=lambda: os.getenv("PEEKI_VISION_MODEL", "claude-sonnet-5-5")
    )
    # Calls need the fastest replies.
    call_model: str = field(
        default_factory=lambda: os.getenv("PEEKI_CALL_MODEL", "claude-haiku-5-5")
    )
    elevenlabs_key: str = field(default_factory=lambda: os.getenv("ELEVEN_LABS_API_KEY", ""))
    call_voice_id: str = "BRruTxiLM2nszrcCIpz1"
    # The Goofy Cartoon Kid clone is fine-tuned for eleven_v4 and eleven_v4_turbo too.
    call_tts_model: str = field(
        default_factory=lambda: os.getenv("PEEKI_CALL_TTS_MODEL", "eleven_multilingual_v2")
    )
    call_vad_seconds: float = field(
        default_factory=lambda: float(os.getenv("PEEKI_CALL_VAD_SECONDS", "0.8"))
    )
    voice_alerts: bool = field(
        default_factory=lambda: os.getenv("PEEKI_VOICE_ALERTS", "1") not in ("", "0", "false")
    )
    public_url: str = field(
        default_factory=lambda: os.getenv("PEEKI_PUBLIC_URL", "https://peeki.tech")
    )
    snapshot_hours: float = field(
        default_factory=lambda: float(os.getenv("PEEKI_SNAPSHOT_HOURS", "24"))
    )
    # Sent to the camera live, so a re-mounted board needs no reflash.
    camera_vflip: bool = field(
        default_factory=lambda: os.getenv("PEEKI_CAMERA_VFLIP", "1") not in ("", "0", "false")
    )
    camera_hmirror: bool = field(
        default_factory=lambda: os.getenv("PEEKI_CAMERA_HMIRROR", "0") not in ("", "0", "false")
    )
    # Device-only TLS listener for cameras on the laptop's own hotspot (scripts/local_tls.py).
    local_port: int = field(default_factory=lambda: int(os.getenv("PEEKI_LOCAL_PORT", "8443")))
    local_tls_dir: Path = field(default_factory=lambda: ROOT / ".data" / "local-tls")
    # The ultrasonic sensor's "someone is close" distance.
    near_cm: float = field(default_factory=lambda: float(os.getenv("PEEKI_NEAR_CM", "80")))
    # Local HH:MM for the automatic daily recap; empty sends recaps only on request.
    digest_time: str = field(default_factory=lambda: os.getenv("PEEKI_DIGEST_TIME", ""))
    portal_password: str = field(default_factory=lambda: os.getenv("PEEKI_PORTAL_PASSWORD", ""))
    device_token: str = field(default_factory=lambda: os.getenv("PEEKI_DEVICE_TOKEN", ""))
    agent_token: str = field(default_factory=lambda: os.getenv("PEEKI_AGENT_TOKEN", ""))
    device_id: str = field(default_factory=lambda: os.getenv("PEEKI_DEVICE_ID", "peeki-cam"))
    device_name: str = field(default_factory=lambda: os.getenv("PEEKI_DEVICE_NAME", "Living room"))
    timezone: str = field(default_factory=lambda: os.getenv("PEEKI_TIMEZONE", "America/Detroit"))
    owner_name: str = field(default_factory=lambda: os.getenv("PEEKI_OWNER_NAME", "Your"))
    diff_threshold: float = field(
        default_factory=lambda: float(os.getenv("PEEKI_DIFF_THRESHOLD", ".035"))
    )
    inference_interval: float = field(
        default_factory=lambda: float(os.getenv("PEEKI_INFERENCE_INTERVAL", "5"))
    )
    refresh_interval: float = field(
        default_factory=lambda: float(os.getenv("PEEKI_REFRESH_INTERVAL", "60"))
    )
