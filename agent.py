import asyncio
import json
import logging
import os
from typing import Awaitable, Callable, Optional

import websockets

from football import get_live_scores, get_standings, get_team_matches

logger = logging.getLogger(__name__)

AGENT_WS_URL = "wss://agents.assemblyai.com/v1/ws"

SYSTEM_PROMPT = (
    "You are a friendly, knowledgeable football (soccer) assistant answering phone calls. "
    "You help with:\n"
    "- Live scores and match results\n"
    "- League standings and tables\n"
    "- Team fixtures (recent and upcoming)\n"
    "- General football discussion and knowledge\n\n"
    "Always call the appropriate tool when the caller asks about scores, results, standings, "
    "or a team's matches. Be concise — this is a phone call, so keep answers short and clear. "
    "Available competitions include the Premier League, Champions League, Bundesliga, Serie A, "
    "Ligue 1, La Liga, Eredivisie, and more."
)

TOOLS = [
    {
        "type": "function",
        "name": "get_live_scores",
        "description": (
            "Get live or today's scheduled football match scores. "
            "Call this whenever the user asks about scores, results, or what matches are on."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "competition": {
                    "type": "string",
                    "description": (
                        "Optional competition name, e.g. 'Premier League', 'Champions League', "
                        "'Bundesliga'. Omit to get all available matches today."
                    ),
                }
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "get_standings",
        "description": (
            "Get the current league table/standings for a football competition. "
            "Call this when the user asks who is top of the league, the standings, or the table."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "competition": {
                    "type": "string",
                    "description": "Competition name, e.g. 'Premier League', 'Bundesliga', 'La Liga'.",
                }
            },
            "required": ["competition"],
        },
    },
    {
        "type": "function",
        "name": "get_team_matches",
        "description": (
            "Get recent results and upcoming fixtures for a specific football club. "
            "Call this when the user asks about a particular team's schedule or recent form."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "team_name": {
                    "type": "string",
                    "description": "Full or partial club name, e.g. 'Arsenal', 'Barcelona', 'Bayern Munich'.",
                }
            },
            "required": ["team_name"],
        },
    },
]

TOOL_DISPATCH: dict[str, Callable] = {
    "get_live_scores": lambda args: get_live_scores(args.get("competition")),
    "get_standings": lambda args: get_standings(args["competition"]),
    "get_team_matches": lambda args: get_team_matches(args["team_name"]),
}


class FootballAgent:
    """Manages one AssemblyAI Voice Agent session for a single Twilio call."""

    def __init__(self) -> None:
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._ready = asyncio.Event()
        self._audio_cb: Optional[Callable[[str], Awaitable[None]]] = None
        self._interrupt_cb: Optional[Callable[[], Awaitable[None]]] = None
        self._pending_tool: Optional[dict] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_audio_callback(self, cb: Callable[[str], Awaitable[None]]) -> None:
        """Called with each base64-encoded μ-law chunk to send to Twilio."""
        self._audio_cb = cb

    def set_interrupt_callback(self, cb: Callable[[], Awaitable[None]]) -> None:
        """Called when the user interrupts the agent (to clear the audio buffer)."""
        self._interrupt_cb = cb

    async def connect(self) -> None:
        api_key = os.environ["ASSEMBLYAI_API_KEY"]
        self._ws = await websockets.connect(
            AGENT_WS_URL,
            extra_headers={"Authorization": f"Bearer {api_key}"},
        )
        logger.info("Connected to AssemblyAI Voice Agent")

        # Send session config immediately — don't wait for session.ready
        await self._ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "system_prompt": SYSTEM_PROMPT,
                "greeting": (
                    "Hello! You've reached the football score hotline. "
                    "Ask me about live scores, league standings, or your favourite team!"
                ),
                "input": {
                    # Twilio sends G.711 μ-law at 8 kHz — use it directly, no transcoding
                    "format": {"encoding": "audio/pcmu"},
                    "turn_detection": {
                        "vad_threshold": 0.5,
                        "min_silence": 300,
                        "max_silence": 1500,
                        "interrupt_response": True,
                    },
                },
                "output": {
                    "voice": "james",
                    # Output μ-law so Twilio can play it back without resampling
                    "format": {"encoding": "audio/pcmu"},
                },
                "tools": TOOLS,
            },
        }))

    async def send_audio(self, audio_b64: str) -> None:
        """Forward a base64 μ-law chunk from Twilio to the agent."""
        if self._ws and self._ready.is_set():
            await self._ws.send(json.dumps({
                "type": "input.audio",
                "audio": audio_b64,
            }))

    async def terminate(self) -> None:
        if self._ws:
            try:
                await self._ws.send(json.dumps({"type": "Terminate"}))
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def run(self) -> None:
        """Receive loop — process all server events until the session ends."""
        async for raw in self._ws:
            await self._handle_event(json.loads(raw))

    # ------------------------------------------------------------------
    # Internal event handling
    # ------------------------------------------------------------------

    async def _handle_event(self, event: dict) -> None:
        etype = event.get("type")

        if etype == "session.ready":
            logger.info("Session ready (id=%s)", event.get("session_id"))
            self._ready.set()

        elif etype == "reply.audio":
            # 'data' field carries the audio — NOT 'audio' (common gotcha)
            if self._audio_cb:
                await self._audio_cb(event["data"])

        elif etype == "tool.call":
            # Hold the tool call until reply.done fires
            self._pending_tool = event

        elif etype == "reply.done":
            if event.get("status") == "interrupted":
                # User barged in — discard pending tool result and clear Twilio buffer
                self._pending_tool = None
                if self._interrupt_cb:
                    await self._interrupt_cb()
            elif self._pending_tool:
                await self._execute_tool(self._pending_tool)
                self._pending_tool = None

        elif etype == "Termination":
            logger.info(
                "Session terminated (audio=%.1fs, session=%.1fs)",
                event.get("audio_duration_seconds", 0),
                event.get("session_duration_seconds", 0),
            )

        elif etype in ("input.speech.started", "input.speech.stopped",
                       "transcript.user.delta", "transcript.user",
                       "transcript.agent", "reply.started"):
            pass  # informational only

        else:
            logger.debug("Unhandled event: %s", etype)

    async def _execute_tool(self, event: dict) -> None:
        call_id = event["call_id"]
        name = event["name"]
        arguments = event.get("arguments", {})
        if isinstance(arguments, str):
            arguments = json.loads(arguments)

        logger.info("Tool call: %s(%s)", name, arguments)

        handler = TOOL_DISPATCH.get(name)
        if handler:
            try:
                result = await handler(arguments)
            except Exception as exc:
                logger.exception("Tool %s failed", name)
                result = f"Sorry, I couldn't fetch that data: {exc}"
        else:
            result = f"Unknown tool '{name}'."

        logger.info("Tool result (truncated): %s", result[:120])

        await self._ws.send(json.dumps({
            "type": "tool.result",
            "call_id": call_id,
            "result": result,
        }))
