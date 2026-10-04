"""Generate local tokens and optionally provision the ESP32's private config.

uv run scripts/configure.py
uv run scripts/configure.py --firmware --mguest-sketch ~/S/ECE471/Project1/AI_Thinker_MGuest/AI_Thinker_MGuest.ino
"""

import argparse
import json
import os
import re
import secrets
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", action="store_true")
    parser.add_argument("--mguest-sketch", type=Path)
    parser.add_argument("--ssid", default="MGuest")
    parser.add_argument(
        "--ca-file",
        type=Path,
        help="PEM trust roots for peeki.tech; defaults to system GTS/ISRG/DigiCert roots",
    )
    args = parser.parse_args()
    local = ROOT / ".env.local"
    values = {**dotenv_values(ROOT / ".env"), **dotenv_values(local)}
    additions = {}
    for key in ("PEEKI_PORTAL_PASSWORD", "PEEKI_DEVICE_TOKEN", "PEEKI_AGENT_TOKEN"):
        if not values.get(key):
            additions[key] = secrets.token_urlsafe(32)
    if additions:
        with local.open("a") as file:
            file.write("\n" + "\n".join(f"{k}={v}" for k, v in additions.items()) + "\n")
        local.chmod(0o600)
        values.update(additions)
    print("Local access settings are in .env.local (values not printed).")
    print(
        "Use PEEKI_PORTAL_PASSWORD there to unlock the portal. Set NEON_DATABASE_URL before connecting the agent."
    )
    if not args.firmware:
        return
    portal_body = ""
    if args.mguest_sketch:
        text = args.mguest_sketch.expanduser().read_text()
        match = re.search(r"const char \*PORTAL_BODY\s*=\s*(.*?);", text, re.S)
        if not match:
            raise SystemExit("Could not find PORTAL_BODY in the supplied sketch")
        portal_body = "".join(
            json.loads(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', match.group(1))
        )
    if args.ca_file:
        certificates = args.ca_file.read_text()
    else:
        roots = [
            "GTS_Root_R1",
            "GTS_Root_R2",
            "GTS_Root_R3",
            "GTS_Root_R4",
            "ISRG_Root_X1",
            "ISRG_Root_X2",
            "DigiCert_Global_Root_G2",
        ]
        certificates = "\n".join(
            p.read_text() for name in roots if (p := Path(f"/etc/ssl/certs/{name}.pem")).exists()
        )
    if not certificates:
        raise SystemExit("Supply --ca-file with the endpoint's trusted PEM roots")
    config = {
        "PEEKI_WIFI_SSID": args.ssid,
        "PEEKI_WIFI_PASSWORD": os.getenv("PEEKI_WIFI_PASSWORD", ""),
        "PEEKI_SERVER_URL": values.get("PEEKI_PUBLIC_URL") or "https://peeki.tech",
        "PEEKI_DEVICE_TOKEN": values["PEEKI_DEVICE_TOKEN"],
        "PEEKI_PORTAL_HOST": "wifi-aruba.its.umich.edu",
        "PEEKI_PORTAL_PATH": "/cgi-bin/login",
        "PEEKI_PORTAL_BODY": portal_body,
    }
    path = ROOT / "firmware/PeekiCam/config.h"
    if path.exists():
        raise SystemExit(
            "config.h already exists; preserve/edit it or move it aside before regenerating"
        )
    path.write_text(
        "#pragma once\n"
        + "\n".join(f"#define {k} {json.dumps(v)}" for k, v in config.items())
        + '\nstatic const char PEEKI_CA_CERT[] = R"PEM(\n'
        + certificates
        + ')PEM";\n'
    )
    path.chmod(0o600)
    print("Wrote firmware/PeekiCam/config.h. No firmware was flashed.")


if __name__ == "__main__":
    main()
