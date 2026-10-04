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
    xai_key: str = field(default_factory=lambda: os.getenv("XAI_API_KEY", ""))
    model: str = field(default_factory=lambda: os.getenv("XAI_MODEL", "grok-4.7"))
    vision_model: str = field(default_factory=lambda: os.getenv("XAI_VISION_MODEL", "grok-4.7"))
    call_model: str = "grok-4.20-0309-non-reasoning"
    elevenlabs_key: str = field(default_factory=lambda: os.getenv("ELEVEN_LABS_API_KEY", ""))
    call_voice_id: str = "BRruTxiLM2nszrcCIpz1"
    call_tts_model: str = "eleven_multilingual_v2"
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
