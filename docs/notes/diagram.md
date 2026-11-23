# Peeki runtime

```text
ESP32-CAM in a powered box
  │ Wi-Fi, outbound HTTPS (change-triggered JPEGs + heartbeat)
  ▼
https://peeki.tech
  │ Cloudflare Tunnel
  ▼
Local FastAPI server ───────────────────── Svelte portal
  │                                          │
  ├── transient frames → Grok vision          ├── live preview
  │                         │                ├── debug chat
  │                 descriptions + matches   ├── watches
  │                         ▼                └── memory timeline
  ├────────────────────── Neon
  │                 visual logs, watches,
  │                 conversations, durable jobs
  │
  └── internal tool/job API ↔ agent.py ↔ Relay ↔ owner
                                │
                          Grok + tool loop
```

Browser chat and `agent.py` share `peeki/brain.py`. Device tokens, portal sessions,
and agent tokens are separate. Calls come later, with mascot + camera inset.
