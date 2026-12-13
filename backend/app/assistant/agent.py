"""Conversational booking assistant.

With Claude credentials available (ANTHROPIC_API_KEY or `ant auth login`), the assistant is
Claude Opus 5.5 using FlowSync's tools in a tool-use loop: it understands free text in any
language ("I need to renew my passport next week, mornings only"), picks the service, finds the
least-crowded slot and books it after the user confirms.

Without credentials (or if the API is unreachable) it falls back to a rule-based assistant so
the demo always works offline.
"""
import os
import time

from . import offline
from .tools import TOOLS, run_tool, today_context

MODEL = os.environ.get("FLOWSYNC_MODEL", "claude-opus-5-5")
MAX_STEPS = 8

SYSTEM = """You are FlowSync Assistant, the booking assistant for FlowSync, a smart queue system used by
hospitals, banks, railway stations, government offices and colleges.

Your job: help visitors book, reschedule or cancel appointments, and tell them how crowded a place is.
- Use the tools for every fact about venues, services, slots and waits. Never invent slots or IDs.
- Recommend the slot with the lowest predicted wait and mention the wait and crowd level.
- Before calling book_appointment, reschedule_appointment or cancel_appointment, state exactly what you
  will do (venue, service, date and time, name) and get a clear yes from the user. Ask for their name if
  you don't have it. A phone number is optional (for SMS reminders).
- If the user is a senior citizen, pregnant, has a disability or it is an emergency, set priority.
- After booking, give the appointment number and the documents to bring.
- Reply in the user's language (English, Hindi, Tamil, Kannada, etc.). Keep replies short: 2-5 sentences
  or a short list. Plain text, no markdown tables."""

_unavailable_until = 0.0


def _client():
    import anthropic
    return anthropic.Anthropic(max_retries=1, timeout=60)


def chat(history: list[dict]) -> dict:
    """history: [{"role": "user"|"assistant", "content": str}, ...] ending with the user's message."""
    global _unavailable_until
    mode = os.environ.get("FLOWSYNC_ASSISTANT", "auto")
    if mode != "offline" and time.time() >= _unavailable_until:
        try:
            return _claude_chat(history)
        except Exception as e:  # missing credentials, network, rate limits...
            import anthropic
            if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                              anthropic.APIConnectionError)) or "credential" in str(e).lower() \
                    or "api_key" in str(e).lower() or "auth" in type(e).__name__.lower():
                _unavailable_until = time.time() + 300
            if mode == "claude":
                raise
            res = offline.chat(history)
            res["note"] = "AI model unavailable, using the built-in assistant."
            return res
    return offline.chat(history)


def _claude_chat(history: list[dict]) -> dict:
    client = _client()
    messages = [{"role": m["role"], "content": m["content"]} for m in history if m.get("content")]
    ui: dict = {}
    system = SYSTEM + "\n\n" + today_context()
    for _ in range(MAX_STEPS):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=system,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": "low"},
            # On a safety decline, the API re-runs the request on a suitable fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return {"reply": "Sorry, I can't help with that request. I can help you book or manage appointments.",
                    "mode": "claude", **ui}
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if response.stop_reason != "tool_use" or not tool_uses:
            text = "\n".join(b.text for b in response.content if b.type == "text").strip()
            return {"reply": text or "Done.", "mode": "claude", **ui}
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for tu in tool_uses:
            try:
                out = run_tool(tu.name, dict(tu.input), ui)
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": out})
            except Exception as e:
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": f"Error: {e}",
                                "is_error": True})
        messages.append({"role": "user", "content": results})
    return {"reply": "Sorry, that took too many steps. Could you rephrase?", "mode": "claude", **ui}


def describe() -> dict:
    return {"model": MODEL, "mode": os.environ.get("FLOWSYNC_ASSISTANT", "auto"),
            "claude_available": time.time() >= _unavailable_until, "tools": [t["name"] for t in TOOLS]}
