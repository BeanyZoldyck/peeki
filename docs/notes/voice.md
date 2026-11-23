# Peeki voice — Goofy (nasal, fast-paced, energetic)

ElevenLabs Text-to-Speech voice selected as a candidate for Peeki's spoken
replies. High-energy, high-pitched cartoon voice that fits a small, cheeky
camera bear.

## Identifiers

| Field | Value |
| --- | --- |
| Library name | Goofy - Nasal, Fast-Paced and Energetic |
| Name in account | Goofy Cartoon Kid |
| Voice ID | `BRruTxiLM2nszrcCIpz1` |
| Public owner ID | `0554972bf2eea2cee9b6ccc9493be9ab1d74fe095af765c8e32813071e92f6d5` |
| Category | professional (community/library voice, copied to account) |
| Language | en (`en-CA`) |
| Added to account | true (bookmarked) |

## Labels

- Accent: canadian
- Gender: male
- Age: young
- Descriptive: upbeat
- Use case: characters_animation
- Locale: en-CA
- Language: en

## Description (from ElevenLabs)

> High-energy, goofy cartoon-children voice perfect for video games, Social
> Media memes, animated skits, storytime narration, comedy shorts, and character
> dialogue. Super expressive, high-pitched, and funny. Great for creators
> needing a young voice that stands out.

## Supported models

`eleven_multilingual_v2`, `eleven_turbo_v2_5`, `eleven_flash_v2_5`,
`eleven_turbo_v2`, `eleven_flash_v2`, `eleven_v2_5_flash`, `eleven_v2_flash`

Fine-tuned states are available for `eleven_turbo_v2`, `eleven_turbo_v2_5`,
`eleven_v2_flash`, `eleven_v2_5_flash`, `eleven_flash_v2`,
`eleven_multilingual_v2`, and `eleven_flash_v2_5`.

## Voice settings

Account defaults:

```json
{
  "stability": 0.5,
  "similarity_boost": 0.75,
  "style": 0.0,
  "use_speaker_boost": true,
  "speed": 1.0
}
```

Settings used for the Peeki sample (more expressive than the defaults):

```json
{
  "stability": 0.4,
  "similarity_boost": 0.75,
  "style": 0.5,
  "use_speaker_boost": true
}
```

## Sample

- File: `/tmp/opencode/peeki-goofy-nasal.mp3`
- Model: `eleven_multilingual_v2`, output format `mp3_44100_128`
- Script:
  > Hey, I'm Peeki! I've got a camera, I've got a memory, and buddy, I don't
  > miss a thing. Someone just walked in... and yeah, I saw it. Relax, your
  > secrets are safe with me. Mostly.

Play with:

```sh
mpv /tmp/opencode/peeki-goofy-nasal.mp3
```

## Reproduce

Requires `ELEVEN_LABS_API_KEY` in the environment (see `.env`).

```sh
curl -s -X POST \
  -H "xi-api-key: $ELEVEN_LABS_API_KEY" \
  -H "Content-Type: application/json" \
  "https://api.elevenlabs.io/v1/text-to-speech/BRruTxiLM2nszrcCIpz1?output_format=mp3_44100_128" \
  -d '{
    "text": "Hey, I am Peeki!",
    "model_id": "eleven_multilingual_v2",
    "voice_settings": {
      "stability": 0.4,
      "similarity_boost": 0.75,
      "style": 0.5,
      "use_speaker_boost": true
    }
  }' \
  -o peeki-goofy-nasal.mp3
```

## Notes

- Retrieved from the ElevenLabs API on 2026-10-04.
- Original preview: https://storage.googleapis.com/eleven-public-prod/database/user/IRg5QTQNm6SfSozVvMmFieR8Q7m1/voices/BRruTxiLM2nszrcCIpz1/JqhbzTpefslqnP2tFdI2.mp3
- Library usage at time of retrieval: ~10.66M characters in 1 year,
  ~221k in 7 days, cloned by ~14.4k users.
- `notice_period` is 730 days for this library voice.
- Not yet wired into `agent.py`; this is a candidate for evaluation.
