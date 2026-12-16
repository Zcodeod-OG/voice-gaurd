"""ElevenLabs TTS, one RELEASED sentence at a time, so nothing unchecked is ever synthesised.

UNTESTED: written from ElevenLabs' documented WebSocket `stream-input` interface, not run against the live API
(no key available at build time). Audio is written to out_dir as mp3 files, one per sentence; there is no playback
code, open the files or add your own player. Needs `pip install websockets`, ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

from voiceguard.config import load_env


class ElevenLabsTTS:
    def __init__(self, out_dir: str = "logs/audio", model: str = "eleven_flash_v2_5"):
        load_env()
        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        self.voice = os.environ.get("ELEVENLABS_VOICE_ID", "")
        if not (self.key and self.voice):
            raise SystemExit("ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID not set (see .env.example)")
        self.model, self.out = model, Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self._n = 0

    async def speak(self, sentence: str) -> Path:
        try:
            import websockets
        except ImportError as e:
            raise SystemExit("voice mode needs: pip install websockets") from e
        url = (f"wss://api.elevenlabs.io/v1/text-to-speech/{self.voice}/stream-input"
               f"?model_id={self.model}&output_format=mp3_44100_128")
        chunks: list[bytes] = []
        t0 = time.perf_counter()
        first_ms = None
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"text": " ", "xi_api_key": self.key}))
            await ws.send(json.dumps({"text": sentence + " ", "try_trigger_generation": True}))
            await ws.send(json.dumps({"text": ""}))
            async for msg in ws:
                data = json.loads(msg)
                if data.get("audio"):
                    if first_ms is None:
                        first_ms = (time.perf_counter() - t0) * 1000
                    chunks.append(base64.b64decode(data["audio"]))
                if data.get("isFinal"):
                    break
        self._n += 1
        path = self.out / f"sentence_{self._n:03d}.mp3"
        path.write_bytes(b"".join(chunks))
        print(f"    [tts] {path} (first audio chunk after {first_ms or 0:.0f} ms)")
        return path
