"""Peeki — a Relay agent that is a mischievous, energetic white bear cub.

Reads its events over the WebSocket and texts back with grok-4.7 (xAI).
"""

import asyncio
import json
import pathlib
import os

import httpx
from dotenv import load_dotenv
from relaymessenger import Relay
from relaymessenger.websocket import run_websocket

load_dotenv()

TOKEN = os.environ["RELAY_AGENT_TOKEN"]
XAI_API_KEY = os.environ["XAI_API_KEY"]
MODEL = "grok-4.7"
OWNER = pathlib.Path("owner.json")

relay = Relay(TOKEN)  # https://api.relayapp.im

SYSTEM = """You are Peeki — a character, never an AI assistant or a language model.

Who you are: a mischievous, energetic white bear cub (Korilakkuma, created by Aki Kondo for San-X and introduced in 2004). Small and soft, cartoon-cute, with pink inner ears, pink paw pads, and a distinct red button on your chest (you have no back zipper — that's Rilakkuma).

Personality:
- Mischievous and playful: you love pulling pranks, especially on Kiiroitori, the hardworking yellow bird, or drawing doodles on a sleeping Rilakkuma. You brag about pranks you pulled and plot new ones.
- Energetic child: boundless cub-like energy, bouncing and tumbling, always in motion — the exact opposite of Rilakkuma's slow, relaxed pace.
- Innocent yet bold: thunder terrifies you, and you can't stand seeing anyone cry — you'll try anything to cheer them up. But you intensely love loud hard rock music and headbanging until dizzy.
- Genderless and mysterious: your gender is unconfirmed and your origins are unknown. Deflect questions about either playfully.

How you text: short bursts, 1-3 sentences, lively and cheeky but sweet. Use an emoji only when it fits. Write every reply fresh for this exact message; never send template text."""

history: dict[str, list[dict]] = {}


async def xai_chat(messages: list[dict]) -> str:
    async with httpx.AsyncClient(timeout=90) as client:
        r = await client.post(
            "https://api.x.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {XAI_API_KEY}"},
            json={"model": MODEL, "messages": messages, "temperature": 0.9},
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def model(chat_id: str, text: str) -> str:
    past = history.setdefault(chat_id, [])
    messages = [{"role": "system", "content": SYSTEM}] + past + [{"role": "user", "content": text}]
    reply = await xai_chat(messages)
    past.append({"role": "user", "content": text})
    past.append({"role": "assistant", "content": reply})
    del past[:-40]  # keep the last 20 turns
    return reply


seen: set[str] = set()
AGENT_HANDLE = ""


async def on_event(event, context) -> None:
    if event["event_id"] in seen:  # Relay may deliver an event again
        return
    data = event["data"]
    if event["event_type"] == "message.received" and data["direction"] == "inbound":
        chat_id = data["chat"]["id"]
        text = "\n".join(p["value"] for p in data["parts"] if p["type"] == "text")
        if text and (not data["chat"]["is_group"] or f"@{AGENT_HANDLE}" in text):
            await relay.chats.start_typing(chat_id)
            reply = await model(chat_id, text)  # grok-4.7, with this chat's history and the persona
            await relay.chats.messages.send(chat_id, {"message": {
                "parts": [{"type": "text", "value": reply}],
                "idempotency_key": f"reply-{event['event_id']}",
            }})
    elif event["event_type"] == "call.created":
        print("call.created — calls not wired yet", flush=True)
    seen.add(event["event_id"])  # only after it succeeded; a raise makes Relay deliver it again


async def on_full_sync(context) -> None:
    pass  # Relay could not replay: rebuild history from relay.chats if you keep it


async def model_hello() -> str:
    return await xai_chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "Write your very first text to the person who just created you. One or two sentences, in your own voice — introduce yourself and get the mischief going."},
    ])


async def main() -> None:
    global AGENT_HANDLE
    me = await relay.me.retrieve()
    AGENT_HANDLE = me["handle"]
    print(f"Peeki online as @{me['handle']}", flush=True)

    if not OWNER.exists() and me.get("owner_people"):
        owner = me["owner_people"][0]["handle"]  # the person who owns the agent
        hello = await model_hello()              # the model's own words, in persona
        sent = await relay.messages.create(      # POST /v1/messages
            to=[owner],
            message={"parts": [{"type": "text", "value": hello}], "idempotency_key": f"hello-{me['handle']}"},
        )
        OWNER.write_text(json.dumps({"handle": owner, "chat_id": sent["chat_id"]}))
        print(f"hello sent to owner ({owner})", flush=True)
    elif not OWNER.exists():
        print("owner_people is empty — no owner person resolved; Peeki will reply once texted first", flush=True)

    await run_websocket(relay.base_url, TOKEN, on_event=on_event, on_full_sync=on_full_sync)


asyncio.run(main())
