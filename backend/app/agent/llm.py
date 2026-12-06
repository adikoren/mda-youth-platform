"""The model behind the scheduling-proposal agent (Steps 3–4). One method: send a system prompt and a user message,
get back a JSON object that matches a schema (structured outputs). Tests use a fake with the same method; real
calls happen only when MDA_AGENT_MODE=claude, with the key from ANTHROPIC_API_KEY."""
import json
from typing import Protocol

from app.core.config import get_settings


class AgentError(Exception):
    """The model could not produce a usable answer (refusal, truncation, API failure, agent switched off).
    code is stable and safe to store; nothing from the prompt or the notes is put in it."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


class LLM(Protocol):
    model: str

    def json(self, system: str, user: str, schema: dict) -> dict: ...


class ClaudeLLM:
    """Claude through the Anthropic SDK: adaptive thinking, structured JSON output, and the server-side refusal
    fallback. Opus 5.5 does not accept forced tool choice, so the answer shape comes from output_config.format."""

    def __init__(self, model: str, effort: str):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.model = model
        self.effort = effort
        # One entry per call: what the API reported (model, stop reason, token usage) and the wall time. Never the
        # prompt or the answer, so it is safe to log.
        self.calls: list[dict] = []

    def json(self, system: str, user: str, schema: dict) -> dict:
        import time
        a = self._anthropic
        started = time.monotonic()
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except a.RateLimitError as e:
            self.calls.append({"ok": False, "error": "rate_limited", "ms": round((time.monotonic() - started) * 1000)})
            raise AgentError("rate_limited", str(e.message)) from e
        except a.APIStatusError as e:
            self.calls.append({"ok": False, "error": f"api_error {e.status_code}",
                               "ms": round((time.monotonic() - started) * 1000)})
            raise AgentError("api_error", f"{e.status_code}") from e
        except a.APIConnectionError as e:
            self.calls.append({"ok": False, "error": "api_unreachable", "ms": round((time.monotonic() - started) * 1000)})
            raise AgentError("api_unreachable") from e
        usage = getattr(response, "usage", None)
        self.calls.append({
            "ok": True, "model": getattr(response, "model", None), "stop_reason": response.stop_reason,
            "ms": round((time.monotonic() - started) * 1000),
            "input_tokens": getattr(usage, "input_tokens", None), "output_tokens": getattr(usage, "output_tokens", None),
            "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None)})
        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details else None
            raise AgentError("refused", str(category or ""))
        if response.stop_reason == "max_tokens":
            raise AgentError("truncated")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise AgentError("no_answer")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise AgentError("bad_json") from e


def get_llm() -> LLM:
    settings = get_settings()
    if settings.agent_mode != "claude":
        raise AgentError("agent_off", "MDA_AGENT_MODE is not 'claude'")
    return ClaudeLLM(settings.agent_model, settings.agent_effort)
