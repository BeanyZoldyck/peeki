#!/usr/bin/env python3
"""Let the camera reach this laptop's server directly over its own hotspot.

Creates a private certificate for the hotspot gateway (NetworkManager shares as
10.42.0.1) in .data/local-tls/, then pins it in firmware/PeekiCam/config.h. The
server's local listener and the firmware both use it; rebuild and flash afterwards.

    uv run python scripts/local_tls.py [--host 10.42.0.1] [--port 8443]
"""

import argparse
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TLS = ROOT / ".data" / "local-tls"
CONFIG = ROOT / "firmware" / "PeekiCam" / "config.h"
MARK = "// Local hotspot link (scripts/local_tls.py)"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="10.42.0.1")
    parser.add_argument("--port", type=int, default=8443)
    args = parser.parse_args()
    if not CONFIG.exists():
        raise SystemExit("Create config.h first with scripts/configure.py --firmware")
    TLS.mkdir(parents=True, exist_ok=True)
    cert, key = TLS / "cert.pem", TLS / "key.pem"
    if not cert.exists():
        # ECDSA P-256 keeps the ESP32 handshake fast. The camera pins this exact
        # certificate, so nothing else needs to trust it.
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-nodes", "-days", "3650", "-subj", f"/CN={args.host}",
             "-addext", f"subjectAltName=IP:{args.host},DNS:{args.host}",
             "-keyout", str(key), "-out", str(cert)],
            check=True,
            capture_output=True,
        )
        key.chmod(0o600)
        print(f"Created {cert.relative_to(ROOT)}")
    text = re.sub(re.escape(MARK) + r".*?\)PEM\";\n", "", CONFIG.read_text(), flags=re.S)
    text = text.rstrip("\n") + (
        f"\n{MARK}\n#define PEEKI_LOCAL_HOST \"{args.host}\"\n#define PEEKI_LOCAL_PORT {args.port}\n"
        f"static const char PEEKI_LOCAL_CA[] = R\"PEM(\n{cert.read_text()})PEM\";\n"
    )
    CONFIG.write_text(text)
    print(f"Pinned it in {CONFIG.relative_to(ROOT)} for {args.host}:{args.port}. Rebuild and flash.")


if __name__ == "__main__":
    main()
