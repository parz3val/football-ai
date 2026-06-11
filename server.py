"""
Football Score Helper — Twilio + AssemblyAI Voice Agent bridge.

Flow:
  Caller dials Twilio number
    → Twilio calls POST /twiml
    → Returns <Connect><Stream> pointing to wss://<host>/ws
    → Twilio opens WebSocket to /ws, streams G.711 μ-law audio
    → We forward audio to AssemblyAI Voice Agent (also μ-law, zero transcoding)
    → AssemblyAI responds with μ-law audio chunks in reply.audio events
    → We relay those chunks back to Twilio, who plays them to the caller
"""

import asyncio
import json
import logging
import os

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

load_dotenv()

# Validate required env vars at startup
_REQUIRED = ["ASSEMBLYAI_API_KEY", "FOOTBALL_API_KEY", "SERVER_HOST"]
_missing = [k for k in _REQUIRED if not os.environ.get(k)]
if _missing:
    raise RuntimeError(f"Missing environment variables: {', '.join(_missing)}")

# Import after env check so modules that read env vars at module level are safe
from agent import FootballAgent  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Football Score Helper")


# ---------------------------------------------------------------------------
# TwiML webhook — Twilio calls this when a call comes in
# ---------------------------------------------------------------------------

@app.api_route("/twiml", methods=["GET", "POST"])
async def twiml(request: Request) -> Response:
    host = os.environ["SERVER_HOST"]
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="wss://{host}/ws" />
  </Connect>
</Response>"""
    return Response(content=xml, media_type="application/xml")


# ---------------------------------------------------------------------------
# WebSocket endpoint — receives Twilio Media Stream, bridges to AssemblyAI
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(twilio_ws: WebSocket) -> None:
    await twilio_ws.accept()
    agent = FootballAgent()
    stream_sid: str | None = None

    async def send_audio_to_twilio(audio_b64: str) -> None:
        if stream_sid:
            await twilio_ws.send_json({
                "event": "media",
                "streamSid": stream_sid,
                "media": {"payload": audio_b64},
            })

    async def clear_twilio_buffer() -> None:
        """Flush Twilio's playback buffer when the user interrupts the agent."""
        if stream_sid:
            await twilio_ws.send_json({
                "event": "clear",
                "streamSid": stream_sid,
            })

    try:
        await agent.connect()
        agent.set_audio_callback(send_audio_to_twilio)
        agent.set_interrupt_callback(clear_twilio_buffer)

        # Run the AssemblyAI receive loop concurrently
        agent_task = asyncio.create_task(agent.run())

        async for raw in twilio_ws.iter_text():
            data = json.loads(raw)
            event = data.get("event")

            if event == "start":
                stream_sid = data["start"]["streamSid"]
                call_sid = data["start"].get("callSid", "?")
                logger.info("Stream started — streamSid=%s callSid=%s", stream_sid, call_sid)

            elif event == "media":
                # Only forward inbound audio (from the caller) to the agent
                if data["media"].get("track", "inbound") == "inbound":
                    await agent.send_audio(data["media"]["payload"])

            elif event == "stop":
                logger.info("Stream stopped by Twilio")
                break

            elif event == "connected":
                logger.info("Twilio media stream connected")

        agent_task.cancel()
        await agent.terminate()

    except WebSocketDisconnect:
        logger.info("Twilio WebSocket disconnected")
        await agent.terminate()
    except Exception:
        logger.exception("Unexpected error in WebSocket handler")
        await agent.terminate()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=8000,
        log_level="info",
    )
