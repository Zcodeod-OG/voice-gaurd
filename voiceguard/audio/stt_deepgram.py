"""Deepgram streaming STT for a recorded WAV (push-to-talk style).

UNTESTED: written from Deepgram's documented WebSocket interface, not run against the live API
(no key available at build time). Verify before relying on it. Needs `pip install websockets` and DEEPGRAM_API_KEY.
Default model is nova-3 on /v1/listen. Flux (`flux-general-en`) uses a different endpoint and event schema; switch
to it only after reading Deepgram's current docs.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from voiceguard.config import load_env

CHUNK_BYTES = 8000


async def transcribe_wav(path: str, model: str = "nova-3") -> str:
    load_env()
    key = os.environ.get("DEEPGRAM_API_KEY", "")
    if not key:
        raise SystemExit("DEEPGRAM_API_KEY is not set (see .env.example)")
    try:
        import websockets
    except ImportError as e:
        raise SystemExit("voice mode needs: pip install websockets") from e
    url = f"wss://api.deepgram.com/v1/listen?model={model}&smart_format=true&punctuate=true"
    audio = Path(path).read_bytes()
    parts: list[str] = []
    async with websockets.connect(url, additional_headers={"Authorization": f"Token {key}"}) as ws:
        async def send():
            for i in range(0, len(audio), CHUNK_BYTES):
                await ws.send(audio[i : i + CHUNK_BYTES])
                await asyncio.sleep(0)
            await ws.send(json.dumps({"type": "CloseStream"}))

        sender = asyncio.create_task(send())
        async for msg in ws:
            data = json.loads(msg)
            if data.get("type") == "Results" and data.get("is_final"):
                alt = data["channel"]["alternatives"][0]["transcript"]
                if alt:
                    parts.append(alt)
        await sender
    return " ".join(parts).strip()
