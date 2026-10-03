"""
esp32_view.py
--------------------------------
Live visual demo of what the CONNECTED ESP32-CAM sees.

Built on the Project 1 serial camera path:

    AI_Thinker_SerialCam.ino  (ESP32-CAM own OV2640 sensor)
        |  USB serial, 921600 baud, CH340:
        |      [0xA5 0x5A][len:4 LE][jpeg]
        v
    this script  ->  local web dashboard (MJPEG <img> + stats)

It reuses the framing parser / command bytes from
`~/S/ECE471/Project1/Server/esp_cam_vl.py` (which talks to the sketch above),
but instead of a cloud VLM it just shows the frames in a browser.

Connection method
-----------------
USB serial. No Wi-Fi is involved: the ESP32 streams its camera over the USB
cable, which is why it works even on MGuest where laptop<->ESP TCP is dropped.
The CH340 auto-resets the board when the port opens, and it can re-enumerate
(ttyUSB0 -> ttyUSB1); this script auto-detects the port and reconnects.

Usage:
    python3 esp32_view.py
    python3 esp32_view.py --port /dev/ttyUSB1 --baud 921600
    python3 esp32_view.py --host 0.0.0.0 --web-port 8765
    python3 esp32_view.py --no-reset

Then open http://127.0.0.1:8765/ in a browser.
"""

import argparse
import glob
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ────────────────────────────────
# Protocol constants (must match AI_Thinker_SerialCam.ino)
# ────────────────────────────────
FRAME_MAGIC_0 = 0xA5
FRAME_MAGIC_1 = 0x5A
CMD_LED = b"\xC3\x3C\x01"     # laptop -> ESP32: flicker the flash LED
MAX_FRAME = 1_000_000         # sanity bound on the length prefix
BOOT_WAIT = 5.0               # CH340 auto-reset reboots the board on open
READ_STALL = 6.0              # reopen the port if no bytes arrive this long
FRESH_FRAME = 3.0             # a frame younger than this means "live"


def resolve_port(port: str) -> str:
    """Turn 'auto' into the CH340's device node (it re-enumerates ttyUSB0/1/...)."""
    if port and port != "auto":
        return port
    for p in sorted(glob.glob("/dev/serial/by-id/*")):
        if "1a86" in p or "ch340" in p.lower():
            return os.path.realpath(p)
    usb = sorted(glob.glob("/dev/ttyUSB*"))
    if usb:
        return usb[0]
    raise RuntimeError("no USB serial device found (looked for CH340 / ttyUSB*)")


class Esp32SerialCamera:
    """Reads length-prefixed JPEG frames over USB serial, reconnecting on its own.

    Reuses the framing from SerialCamClient in esp_cam_vl.py, with a supervisor
    loop so a stalled/re-enumerated port recovers without restarting the app, and
    a condition variable so HTTP streamers wake up as soon as a frame arrives.
    """

    def __init__(self, port: str, baud: int, reset: bool = True):
        self.port_arg = port
        self.baud = baud
        self.reset = reset

        self._cond = threading.Condition()
        self._ser = None
        self._port = None
        self._wlock = threading.Lock()

        self._latest = None       # most recent JPEG bytes
        self.frames = 0
        self.bad = 0
        self.fps = 0.0
        self.width = 0
        self.height = 0
        self.reconnects = 0
        self.last_error = ""
        self._t = time.time()
        self._t_count = 0
        self._last_frame_at = 0.0
        self._last_byte_at = 0.0
        self._running = True

        threading.Thread(target=self._run, daemon=True).start()

    # ── supervisor ────────────────────────────────────────────────
    def _run(self):
        first = True
        while self._running:
            if not first:
                with self._cond:
                    self.reconnects += 1
            first = False
            try:
                self._open()
                self._read_loop()
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._close_serial()
            if self._running:
                time.sleep(1.0)

    def _open(self):
        import serial  # pyserial

        p = resolve_port(self.port_arg)
        ser = serial.Serial()
        ser.port = p
        ser.baudrate = self.baud
        ser.timeout = 0.05
        ser.dtr = False   # hold low before open so we don't latch reset
        ser.rts = False
        ser.open()
        if self.reset:
            # Run-mode reset: pulse EN (RTS) with GPIO0 high (DTR low).
            ser.dtr = False
            ser.rts = True
            time.sleep(0.15)
            ser.rts = False
        # CH340 auto-reset reboots the board on open; wait out the boot.
        time.sleep(BOOT_WAIT)
        ser.reset_input_buffer()
        self._ser = ser
        self._port = p
        self._last_byte_at = time.time()

    def _close_serial(self):
        ser, self._ser = self._ser, None
        if ser:
            try:
                ser.close()
            except Exception:
                pass

    # ── frame reader ──────────────────────────────────────────────
    def _read_loop(self):
        state = 0
        ln = 0
        nb = 0
        data = bytearray()
        while self._running:
            ser = self._ser
            if ser is None:
                return
            chunk = ser.read(8192)
            if not chunk:
                if time.time() - self._last_byte_at > READ_STALL:
                    self.last_error = "serial read stalled; reopening"
                    return
                continue
            self._last_byte_at = time.time()
            for b in chunk:
                if state == 0:
                    if b == FRAME_MAGIC_0:
                        state = 1
                elif state == 1:
                    if b == FRAME_MAGIC_1:
                        state = 2
                        ln = 0
                        nb = 0
                    else:
                        state = 1 if b == FRAME_MAGIC_0 else 0
                elif state == 2:
                    ln |= b << (8 * nb)
                    nb += 1
                    if nb == 4:
                        if 0 < ln <= MAX_FRAME:
                            state = 3
                            data = bytearray()
                        else:
                            self.bad += 1
                            state = 0
                else:  # state 3: accumulating a JPEG
                    data.append(b)
                    if len(data) >= ln:
                        self._publish(bytes(data))
                        state = 0

    def _publish(self, jpeg: bytes):
        now = time.time()
        with self._cond:
            self._latest = jpeg
            self.frames += 1
            self._last_frame_at = now
            if now - self._t >= 1.0:
                self.fps = (self.frames - self._t_count) / (now - self._t)
                self._t = now
                self._t_count = self.frames
            self._cond.notify_all()
        if self.width == 0:
            w, h = self._probe_size(jpeg)
            if w:
                self.width, self.height = w, h

    @staticmethod
    def _probe_size(jpeg: bytes):
        i, n = 2, len(jpeg)
        while i + 9 < n:
            if jpeg[i] != 0xFF:
                i += 1
                continue
            marker = jpeg[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                return (jpeg[i + 7] << 8) | jpeg[i + 8], (jpeg[i + 5] << 8) | jpeg[i + 6]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            if i + 3 < n:
                i += 2 + ((jpeg[i + 2] << 8) | jpeg[i + 3])
            else:
                break
        return 0, 0

    # ── public API ────────────────────────────────────────────────
    def wait_frame(self, last, timeout=2.0):
        """Block until a frame different from `last` is available."""
        with self._cond:
            if self._latest is not None and self._latest is not last:
                return self._latest
            self._cond.wait(timeout)
            if self._latest is not None and self._latest is not last:
                return self._latest
            return None

    def latest(self):
        with self._cond:
            return self._latest

    def source_is_live(self):
        with self._cond:
            return (self._last_frame_at > 0
                    and (time.time() - self._last_frame_at) < FRESH_FRAME)

    def status(self):
        with self._cond:
            now = time.time()
            age = now - self._last_frame_at if self._last_frame_at else None
            stream = (f"USB serial ({self._port or self.port_arg} @ {self.baud})")
            return {
                "connected": self.source_is_live(),
                "port": self._port or self.port_arg,
                "baud": self.baud,
                "transport": stream,
                "fps": round(self.fps, 2),
                "frames": self.frames,
                "bad_frames": self.bad,
                "reconnects": self.reconnects,
                "last_error": self.last_error,
                "width": self.width,
                "height": self.height,
                "frame_age_s": round(age, 3) if age is not None else None,
            }

    def flicker(self) -> bool:
        try:
            with self._wlock:
                ser = self._ser
                if ser is None:
                    return False
                for _ in range(3):      # duplicate copy survives a busy line
                    ser.write(CMD_LED)
                    ser.flush()
                    time.sleep(0.03)
            return True
        except Exception:
            return False

    def close(self):
        self._running = False
        self._close_serial()


# ────────────────────────────────
# Web UI
# ────────────────────────────────
PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ESP32-CAM live view</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; background: #0b0f14; color: #d7e0ea;
    font: 15px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
    display: flex; flex-direction: column; align-items: center; padding: 26px 16px 40px;
  }
  h1 { font-size: 19px; font-weight: 650; margin: 0 0 2px; letter-spacing: .2px; }
  .sub { color: #7d8b9c; font-size: 13px; margin-bottom: 18px; }
  .badge {
    display: inline-flex; align-items: center; gap: 7px; margin-bottom: 18px;
    background: #12202b; border: 1px solid #1d3a4d; color: #7fd4ff;
    padding: 6px 12px; border-radius: 999px; font-size: 12.5px;
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #37d67a; box-shadow: 0 0 8px #37d67a; }
  .dot.off { background: #e05252; box-shadow: 0 0 8px #e05252; }
  .stage {
    position: relative; background: #000; border: 1px solid #1b2733;
    border-radius: 14px; overflow: hidden; box-shadow: 0 18px 50px rgba(0,0,0,.55);
    max-width: 960px; width: 100%; min-height: 240px;
  }
  .stage img { display: block; width: 100%; height: auto; }
  .overlay {
    position: absolute; top: 10px; left: 10px; font: 12px/1.3 ui-monospace, Menlo, monospace;
    color: #b6ffce; text-shadow: 0 1px 2px #000; background: rgba(0,0,0,.42);
    padding: 6px 9px; border-radius: 7px; pointer-events: none;
  }
  .controls { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 16px; }
  button {
    background: #16222e; color: #cfe4f5; border: 1px solid #26384a;
    padding: 9px 15px; border-radius: 9px; font-size: 13.5px; cursor: pointer;
  }
  button:hover { background: #1d2d3c; }
  .stats {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
    gap: 10px; width: 100%; max-width: 960px; margin-top: 18px;
  }
  .stat { background: #101a24; border: 1px solid #1b2733; border-radius: 10px; padding: 11px 13px; }
  .stat .k { color: #71829a; font-size: 11px; text-transform: uppercase; letter-spacing: .7px; }
  .stat .v { font: 600 16px/1.3 ui-monospace, Menlo, monospace; color: #eaf2fa; margin-top: 3px; }
  .msg { color: #8fa0b3; margin-top: 22px; font-size: 13px; }
</style>
</head>
<body>
  <h1>ESP32-CAM &mdash; live view</h1>
  <div class="sub">What the connected board sees through its own OV2640 sensor</div>
  <div class="badge"><span id="dot" class="dot off"></span><span id="transport">connecting&hellip;</span></div>

  <div class="stage">
    <img id="feed" src="/stream" alt="ESP32-CAM live feed">
    <div class="overlay" id="overlay">waiting for frames&hellip;</div>
  </div>

  <div class="controls">
    <button onclick="flicker()">Flicker flash LED</button>
    <button onclick="snap()">Save snapshot</button>
    <button onclick="restartFeed()">Restart feed</button>
  </div>

  <div class="stats">
    <div class="stat"><div class="k">Resolution</div><div class="v" id="res">--</div></div>
    <div class="stat"><div class="k">FPS</div><div class="v" id="fps">--</div></div>
    <div class="stat"><div class="k">Frames</div><div class="v" id="frames">--</div></div>
    <div class="stat"><div class="k">Frame age</div><div class="v" id="age">--</div></div>
    <div class="stat"><div class="k">Reconnects</div><div class="v" id="recon">0</div></div>
  </div>
  <div class="msg" id="msg"></div>

<script>
function restartFeed() {
  const img = document.getElementById('feed');
  img.src = '/stream?t=' + Date.now();
}
document.getElementById('feed').addEventListener('error', () => setTimeout(restartFeed, 1500));

async function refresh() {
  try {
    const s = await (await fetch('/status', {cache:'no-store'})).json();
    document.getElementById('transport').textContent = s.transport;
    document.getElementById('dot').className = 'dot' + (s.connected ? '' : ' off');
    document.getElementById('res').textContent = s.width ? s.width + 'x' + s.height : '--';
    document.getElementById('fps').textContent = s.fps.toFixed(1);
    document.getElementById('frames').textContent = s.frames;
    document.getElementById('recon').textContent = s.reconnects;
    document.getElementById('age').textContent = s.frame_age_s == null ? '--' : s.frame_age_s.toFixed(2) + 's';
    document.getElementById('overlay').textContent = s.connected
      ? `${s.width}x${s.height}  ${s.fps.toFixed(1)} fps  #${s.frames}`
      : 'reconnecting\\u2026';
    if (!s.connected && s.last_error) document.getElementById('msg').textContent = s.last_error;
  } catch (e) { /* keep last values */ }
}
async function flicker() {
  try {
    const r = await (await fetch('/led')).text();
    document.getElementById('msg').textContent = 'Flash LED command sent: ' + r;
  } catch (e) { document.getElementById('msg').textContent = 'LED command failed'; }
}
async function snap() {
  const s = await (await fetch('/snapshot', {method:'POST'})).json();
  document.getElementById('msg').textContent = s.ok ? 'Saved ' + s.path : 'Snapshot failed';
}
setInterval(refresh, 700); refresh();
</script>
</body>
</html>
"""


def make_handler(cam: Esp32SerialCamera, outdir: str):
    page = PAGE.encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep the console clean
            pass

        def _send(self, code, ctype, body=b""):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send(200, "text/html; charset=utf-8", page)
            elif path == "/status":
                self._send(200, "application/json", json.dumps(cam.status()).encode())
            elif path == "/led":
                ok = cam.flicker()
                self._send(200, "text/plain", b"ok" if ok else b"failed")
            elif path == "/latest.jpg":
                jpeg = cam.latest()
                if not jpeg:
                    self._send(404, "text/plain", b"no frame yet")
                else:
                    self._send(200, "image/jpeg", jpeg)
            elif path == "/stream":
                self._stream()
            else:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            if self.path.split("?", 1)[0] == "/snapshot":
                jpeg = cam.latest()
                if not jpeg:
                    body = json.dumps({"ok": False}).encode()
                else:
                    stamp = time.strftime("%Y%m%d_%H%M%S")
                    fn = os.path.join(outdir, f"esp32_view_{stamp}.jpg")
                    with open(fn, "wb") as f:
                        f.write(jpeg)
                    body = json.dumps({"ok": True, "path": fn}).encode()
                self._send(200, "application/json", body)
            else:
                self._send(404, "text/plain", b"not found")

        def _stream(self):
            self.send_response(200)
            self.send_header("Age", "0")
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last = None
            try:
                while True:
                    jpeg = cam.wait_frame(last, timeout=2.0)
                    if jpeg is None:
                        if cam.latest() is None:
                            continue
                        jpeg = cam.latest()
                        if jpeg is last:
                            continue
                    last = jpeg
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(jpeg))
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Live browser view of the ESP32-CAM serial feed")
    ap.add_argument("--port", default="auto",
                    help="serial device, or 'auto' to find the CH340 (default)")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--web-port", type=int, default=8765)
    ap.add_argument("--no-reset", action="store_true",
                    help="do not pulse the board reset on connect")
    ap.add_argument("--snapshot-dir", default=None)
    args = ap.parse_args()

    outdir = args.snapshot_dir or os.path.dirname(os.path.abspath(__file__)) or "."
    os.makedirs(outdir, exist_ok=True)

    cam = Esp32SerialCamera(args.port, args.baud, reset=not args.no_reset)
    srv = ThreadingHTTPServer((args.host, args.web_port), make_handler(cam, outdir))
    url = f"http://{args.host}:{args.web_port}/"
    print(f"[ESP] USB serial camera, port={args.port} baud={args.baud}", flush=True)
    print(f"[WEB] live view: {url}   (snapshots -> {outdir})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[WEB] stopped", flush=True)
    finally:
        srv.server_close()
        cam.close()


if __name__ == "__main__":
    main()
