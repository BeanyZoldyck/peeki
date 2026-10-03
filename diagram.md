                    ┌──────────────────┐
                    │       User       │
                    │ Relay / UI/Voice │
                    └────────┬─────────┘
                             │
                    Natural-language request
                             │
                             ▼
                    ┌──────────────────┐
                    │   Grok / LLM     │
                    │ Intent + planner │
                    └────────┬─────────┘
                             │
               ┌─────────────┼─────────────┐
               │             │             │
               ▼             ▼             ▼
          Monitor Rule    DB Query      Identify
               │             │             │
               ▼             ▼             ▼
         Camera / VLM      Neon         Camera frame
               │             │             │
               ▼             ▼             ▼
           Observations → reasoning ← VLM analysis
               │
               ▼
             Neon
               │
               ▼
          Response / alert
               │
          Relay / ElevenLabs
