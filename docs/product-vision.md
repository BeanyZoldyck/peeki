# Peeki — Original Product Vision

> Archived vision document. The current implementation contract is [../PRD.md](../PRD.md).

## 1. Product summary

**Peeki** is a cute, physical AI companion that can perceive the real world through a camera, remember what it observes, and gain new behaviors through natural-language instructions.

Rather than acting as a passive security camera, Peeki is an **extensible real-world agent**:

**see → interpret → remember → respond → act**

The core product principle is that Peeki should only pay special attention to things the user has asked it to care about.

A user might say:

> “Look out for people entering the room.”

Peeki converts that instruction into a persistent visual monitoring rule. From that point forward, its vision pipeline specifically detects and logs events such as **person entered frame**.

Later, the user can ask:

> “Did you see anything yesterday?”

Peeki translates that question into a time range, queries its stored visual memories, reasons over those observations, and returns a concise explanation of what happened.

The same camera can also be used interactively:

> “What is this?”

Peeki analyzes the object centered in its field of view and identifies or explains it.

Longer term, Peeki extends from images into continuous video, allowing behaviors such as exercise form analysis, activity coaching, procedural guidance, and other natural-language-defined visual tasks.

---

# 2. Product vision

Peeki should feel like a **small creature that can be taught what to notice**.

The goal is not to hard-code dozens of computer-vision features. Instead, users should describe the behavior they want:

> “Tell me if someone comes in.”

> “Watch whether my dog gets on the couch.”

> “Remember when I leave my keys here.”

> “Watch my squat form.”

> “Tell me if this pot starts boiling over.”

Those instructions dynamically configure how Peeki interprets incoming real-world data.

The eventual abstraction is:

**natural-language instruction → perception task → real-world observations → structured memory → reasoning/actions**

---

# 3. Primary user experience

Peeki has four initial capability modes.

| Capability | User intent | Peeki behavior |
|---|---|---|
| **Monitor** | “Watch for X.” | Continuously looks for a specified event and records matches. |
| **Review** | “What happened during X?” | Searches stored memories over a time period and summarizes events. |
| **Identify** | “What is this?” | Examines the current frame, especially its center, and identifies/explains the subject. |
| **Interact** | “Do X when Y happens.” | Combines perception, memory and an approved response/action. |

These should feel like one system rather than separate features.

---

# 4. Core architecture

```text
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
```

Peeki consists conceptually of four layers:

**Perception**
- Physical camera
- Image/video capture
- Grok vision-language analysis

**Agent**
- Natural-language intent parsing
- Monitoring-rule generation
- Query planning
- Response generation

**Memory**
- Neon database
- Structured visual logs
- Persistent user monitoring instructions
- Event history

**Communication**
- Relay messaging/calling
- ElevenLabs voice
- Optional web dashboard

---

# 5. Capability 1 — Natural-language monitoring

## User story

The user tells Peeki:

> “Look out for people that enter the room.”

Peeki should understand that this is not merely a question. It is a **persistent observation instruction**.

Peeki creates a monitor such as:

```json
{
  "name": "room_entry",
  "instruction": "Detect when a person enters the room.",
  "target_event": "person_entered_frame",
  "enabled": true
}
```

Peeki then begins periodically analyzing frames from its camera.

The VLM prompt should be generated from the monitoring rule rather than remaining static.

Conceptually:

```text
You are observing a camera.

The user specifically wants you to detect:

"A person entering the room."

Inspect the current frame.

Return structured JSON:

{
  "event_detected": true/false,
  "event_type": "...",
  "description": "...",
  "confidence": 0-1
}
```

If there is no relevant event:

```json
{
  "event_detected": false
}
```

If someone enters:

```json
{
  "event_detected": true,
  "event_type": "person_entered_frame",
  "description": "A person entered through the doorway on the left.",
  "confidence": 0.94
}
```

The result is stored in Neon.

### Important design principle

Peeki should distinguish between:

**general observations**

and

**things the user specifically asked Peeki to care about.**

This allows the perception system to remain extensible without requiring every possible event class to be predefined.

---

# 6. Dynamic monitors

Monitoring instructions should become first-class persistent objects.

Example table:

```text
monitors

id
user_id
device_id
natural_language_instruction
generated_detection_prompt
target_event
enabled
created_at
notification_behavior
```

Examples:

```text
"Tell me if someone walks into the room."

"Watch whether my cat gets onto the counter."

"Let me know if the front door is left open."

"Watch this printer and tell me when the print finishes."
```

Initially, Peeki does not need sophisticated program synthesis.

Grok can convert the instruction into:

1. what visual condition matters;
2. what output schema to use;
3. whether the event should generate an alert.

---

# 7. Capability 2 — Visual memory

Every meaningful observation becomes a **memory**.

Suggested Neon representation:

```text
observations

id
device_id
timestamp
monitor_id
event_type
description
confidence
image_reference
clip_reference
metadata
```

Example:

```json
{
  "timestamp": "2026-10-03T15:41:22",
  "event_type": "person_entered_frame",
  "description": "A person wearing a dark hoodie entered the room.",
  "confidence": 0.94
}
```

You can optionally also store lightweight periodic observations so retrospective queries don't rely exclusively on predefined alerts.

The important concept is:

**Peeki remembers descriptions of the physical world, not just raw video.**

Raw media can exist separately and be retained selectively.

---

# 8. Capability 3 — Review memory

A user can ask:

> “Did you see anything yesterday?”

This should trigger a two-stage process.

### Stage 1 — Convert natural language into a database query

Send the request to Grok:

```text
Current time:
2026-10-03 16:00

User request:
"Did you see anything yesterday?"

Translate the user's request into a time range.

Return JSON only.
```

Possible result:

```json
{
  "start": "2026-10-02T00:00:00",
  "end": "2026-10-03T00:00:00"
}
```

Peeki then queries Neon:

```sql
SELECT *
FROM observations
WHERE timestamp >= :start
AND timestamp < :end
ORDER BY timestamp;
```

### Stage 2 — Reason over retrieved memories

Those observations are fed into another LLM call:

```text
The user asked:

"Did you see anything yesterday?"

These are descriptions generated from Peeki's camera:

09:13 — Person entered room.
09:17 — Person placed backpack on chair.
11:42 — Person left room.
15:08 — Person entered room.
15:10 — Package placed on desk.

Using only these observations, answer the user's question.

Summarize meaningful activity rather than repeating every event.
```

Peeki might respond:

> “A couple things happened. Someone came in around 9:13 and left a backpack on the chair. Later, around 3 PM, someone entered and placed what looked like a package on the desk.”

This is one of Peeki's strongest capabilities because it turns a camera feed into **queryable episodic memory**.

---

# 9. More advanced memory queries

The same mechanism supports:

> “When was the last time someone entered?”

> “Did anyone touch my backpack today?”

> “When did I last have my keys?”

> “Was this chair occupied between 2 and 4?”

> “What happened after I left?”

> “Did anything unusual happen overnight?”

The LLM converts the question into some combination of:

```text
time constraints
semantic filters
event filters
entity filters
```

Then Neon retrieves candidate memories.

The final LLM call reasons only over those retrieved events.

---

# 10. Capability 4 — Identification

The simplest interactive vision mode is:

> “What is this?”

or

> “What am I pointing Peeki at?”

Peeki captures a current frame and sends it to the VLM.

The prompt emphasizes the center of the image:

```text
Identify the primary object or subject located near the center
of this image.

Describe what it is concisely.

If useful, provide additional context about its purpose.
```

Example:

User holds an Arduino board in front of Peeki.

Peeki:

> “That looks like an Arduino Uno development board.”

For a more complicated object:

> “That appears to be an ESP32-CAM development board with a camera module attached.”

The important UX behavior is that the user can **physically point Peeki at something**.

That reinforces that Peeki exists in the real world rather than merely being an image-upload chatbot.

---

# 11. Center-of-frame interaction

A useful convention is:

**When Peeki is explicitly asked to identify something, the center of the camera frame represents user intent.**

This avoids needing pointing detection initially.

You can display a subtle reticle:

```text
        ┌────────────────────┐
        │                    │
        │         ⊕          │
        │                    │
        └────────────────────┘
```

The user simply positions the object inside it.

Later versions could support:

- pointing gestures;
- tracked objects;
- segmentation;
- “this one” references;
- persistent object identity.

---

# 12. Capability 5 — Natural-language extensibility

This is the larger technical idea behind Peeki.

Instead of providing a fixed menu like:

```text
Person detection
Package detection
Pet detection
Door detection
```

Peeki lets the user define visual tasks through language.

For example:

> “Tell me whenever someone sits in this chair.”

Peeki generates a task:

```json
{
  "task_type": "monitor",
  "visual_condition": "A person transitions from not occupying the chair to sitting in the chair.",
  "notification": true
}
```

Another user says:

> “Watch this machine and tell me if that green light turns red.”

Same infrastructure.

The core platform is therefore not:

**AI camera**

but rather:

> **a natural-language interface for programming perception of the physical world.**

That is a stronger underlying product thesis.

---

# 13. Capability 6 — Video understanding

The MVP can use individual frames.

The next major version should reason over **temporal sequences**.

That enables Peeki to understand not merely:

> “A person is in the image.”

but:

> “A person entered.”

> “The person picked up the box.”

> “The person left.”

> “The squat depth was too shallow.”

> “The user completed eight repetitions.”

Video therefore introduces **state changes, motion and behavior**.

---

# 14. Gym / form-check mode

This is a particularly good demonstration of Peeki's extensibility.

The user props Peeki against something and says:

> “Watch my squat form.”

Peeki creates a temporary task.

Potential analysis:

```text
exercise: squat
rep_count: 5

observations:
- knees tracking appropriately
- torso leaned forward on rep 4
- depth decreased on reps 4 and 5
```

Peeki could respond after the set:

> “Five reps. Your first three looked consistent. On the last two, your depth decreased and you leaned forward more.”

Eventually this could operate continuously through video.

The architectural significance is that **the same physical Peeki used to watch a room can become a workout coach through one instruction**.

No firmware rewrite.

No special-purpose interface.

---

# 15. Task lifecycle

Every natural-language request should resolve to one of several internal task types.

```text
OBSERVE_ONCE
MONITOR
REVIEW
IDENTIFY
ANALYZE_VIDEO
ACTION
STOP_MONITOR
```

Examples:

```text
"What is this?"
        ↓
IDENTIFY

"Tell me if anyone comes inside."
        ↓
MONITOR

"What happened yesterday?"
        ↓
REVIEW

"Watch my squat form."
        ↓
ANALYZE_VIDEO

"Stop watching the door."
        ↓
STOP_MONITOR
```

An LLM acts as the router.

---

# 16. Agent command representation

You can standardize these as something like:

```json
{
  "intent": "MONITOR",
  "parameters": {
    "instruction": "Detect people entering the room",
    "notify": true
  }
}
```

Review:

```json
{
  "intent": "REVIEW",
  "parameters": {
    "start_time": "2026-10-02T00:00:00",
    "end_time": "2026-10-03T00:00:00",
    "query": "Did anything happen?"
  }
}
```

Identification:

```json
{
  "intent": "IDENTIFY",
  "parameters": {
    "region": "center"
  }
}
```

That gives Peeki a stable agent protocol even though the user's commands are arbitrary natural language.

---

# 17. Relay integration

Relay should be the primary remote conversation surface.

Users should be able to text:

> “Peeki, did anyone come in?”

> “Start watching the door.”

> “What are you looking at?”

> “Save that.”

And Peeki should proactively message:

> “👀 Someone just entered the room.”

or:

> “Your printer looks finished.”

Relay therefore acts as the communication layer between the physical agent and its owner.

---

# 18. ElevenLabs integration

Peeki should have a recognizable voice.

Voice should support the same capabilities as text:

> “Peeki, what happened while I was gone?”

Peeki retrieves memories and speaks the answer.

For gym mode:

> “Your back is rounding a little.”

For monitoring:

> “Someone just walked in.”

Longer-term, Peeki could have different expressive delivery depending on severity:

```text
normal observation → casual
interesting event → curious
warning → concise/urgent
successful task → playful
```

The mascot then has a persistent **visual and vocal identity**.

---

# 19. Neon integration

Neon acts as Peeki's long-term brain.

Minimum data model:

```text
users
devices
monitors
observations
media
conversations
actions
```

Relationship:

```text
User
 └── Device
      ├── Monitors
      │    └── Observations
      │
      └── Media
```

The most important stored artifacts are:

**monitor**

> what Peeki has been instructed to care about

**observation**

> what Peeki believes happened

**media**

> visual evidence associated with the observation

This provides durable episodic memory.

---

# 20. Safety / privacy model

Because Peeki has a persistent camera, these controls should be explicit.

The device should visibly distinguish:

```text
camera active
monitor active
processing
recording
camera disabled
```

Peeki should also make it easy to say:

> “Stop watching.”

> “Forget today.”

> “Don't save video.”

> “Only notify me; don't record.”

A particularly useful architecture is:

**continuous perception ≠ continuous recording**

Peeki can analyze frames without permanently retaining the source imagery.

Only meaningful events or explicitly requested clips need to be saved.

---

# 21. MVP

For the hackathon, I would constrain Peeki to five things that work extremely reliably:

1. **Identify** — Point Peeki at something and ask what it is.
2. **Monitor** — “Tell me when someone enters.”
3. **Remember** — Persist matching observations to Neon.
4. **Review** — “What happened during the last hour/yesterday?”
5. **Notify** — Peeki messages the user through Relay when the monitored event occurs.

ElevenLabs can provide spoken responses and Peeki's personality.

That is already a complete product loop.

---

# 22. Stretch functionality

After the core loop works:

```text
Video temporal understanding
        ↓
Object tracking
        ↓
Exercise/form analysis
        ↓
User-defined visual tasks
        ↓
Multiple simultaneous monitors
        ↓
Object/person re-identification
        ↓
Physical actions / actuators
```

Eventually:

> “Peeki, keep an eye on my desk while I'm gone. If someone moves the laptop, message me and save the previous thirty seconds.”

That single sentence defines:

**monitor condition + target entity + action + communication behavior + recording policy.**

That's roughly where the long-term product gets interesting.

---

# 23. Product positioning

The cleanest description is:

> **Peeki is a physical AI agent you can teach what to look for. It sees the real world, remembers what happens, and lets you query or extend its behavior using natural language.**

For judges:

> **Most AI agents live inside software. Peeki gives an agent eyes and a persistent presence in the physical world.**

And the cute version:

> **Peeki is a little bear that keeps an eye on things for you.**

The serious technical idea underneath the mascot is **natural-language-programmable perception backed by persistent episodic memory**.

That should be the central thesis of the project.
