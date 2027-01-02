"""The model behind the scheduling-proposal agent. One method: send a system prompt and a user message, get back a JSON
object that matches a schema (structured outputs). Tests use a fake with the same method; real calls happen only when
MDA_AGENT_MODE is "claude" (Anthropic SDK, key from ANTHROPIC_API_KEY) or "openrouter" (OpenRouter's OpenAI-compatible
API over httpx, key from MDA_OPENROUTER_API_KEY; synthetic data only)."""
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


class OpenRouterLLM:
    """A model on OpenRouter (https://openrouter.ai), through its OpenAI-compatible chat API, with a strict JSON schema
    as the answer format. `provider.require_parameters` makes OpenRouter use only providers that honour the schema;
    the answer is still checked by code like any other (validate nodes). Errors map to the same AgentError codes as
    ClaudeLLM, so the graph's retries and fallback behave the same. For testing with synthetic data only: free
    endpoints may keep prompts and outputs."""

    def __init__(self, model: str, api_key: str, base_url: str = "https://openrouter.ai/api/v1",
                 timeout: float = 180.0, transport=None):
        import httpx

        self._httpx = httpx
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                         "X-Title": "scheduling-agent-test"}   # a generic client name only
        self._client = httpx.Client(timeout=timeout, transport=transport)
        self.calls: list[dict] = []

    def json(self, system: str, user: str, schema: dict) -> dict:
        import time
        h = self._httpx
        body = {"model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "answer", "strict": True, "schema": schema}},
                "provider": {"require_parameters": True},
                "max_tokens": 16000}
        started = time.monotonic()

        def failed(code: str, detail: str = "") -> AgentError:
            self.calls.append({"ok": False, "error": f"{code} {detail}".strip(),
                               "ms": round((time.monotonic() - started) * 1000)})
            return AgentError(code, detail)

        try:
            r = self._client.post(self._url, headers=self._headers, json=body)
        except h.TimeoutException as e:
            raise failed("api_unreachable", "timeout") from e
        except h.HTTPError as e:
            raise failed("api_unreachable", type(e).__name__) from e
        if r.status_code == 429:
            raise failed("rate_limited", "429")
        if r.status_code >= 400:
            raise failed("api_error", str(r.status_code))
        try:
            data = r.json()
        except ValueError as e:
            raise failed("api_error", "not json") from e
        if data.get("error"):   # OpenRouter can report a provider error inside a 200 response
            code = (data["error"] or {}).get("code")
            raise failed("rate_limited" if code == 429 else "api_error", str(code or "provider_error"))
        choices = data.get("choices") or []
        if not choices:
            raise failed("no_answer")
        msg, finish = choices[0].get("message") or {}, choices[0].get("finish_reason")
        usage = data.get("usage") or {}
        self.calls.append({"ok": True, "model": data.get("model"), "stop_reason": finish,
                           "ms": round((time.monotonic() - started) * 1000),
                           "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens")})
        if msg.get("refusal"):
            raise AgentError("refused", "")
        if finish == "length":
            raise AgentError("truncated")
        text = msg.get("content")
        if not isinstance(text, str) or not text.strip():
            raise AgentError("no_answer")
        return _parse_json(text)


def _parse_json(text: str) -> dict:
    """The JSON object in the answer. Some models wrap it in a ```json fence even with a schema; nothing else is
    accepted (an object only)."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    try:
        value = json.loads(t)
    except json.JSONDecodeError as e:
        raise AgentError("bad_json") from e
    if not isinstance(value, dict):
        raise AgentError("bad_json")
    return value


def get_llm() -> LLM:
    settings = get_settings()
    if settings.agent_mode == "claude":
        return ClaudeLLM(settings.agent_model, settings.agent_effort)
    if settings.agent_mode == "openrouter":
        if not settings.openrouter_api_key:
            raise AgentError("agent_off", "MDA_OPENROUTER_API_KEY is not set")
        return OpenRouterLLM(settings.openrouter_model, settings.openrouter_api_key, settings.openrouter_base_url,
                             settings.openrouter_timeout_seconds)
    raise AgentError("agent_off", "MDA_AGENT_MODE is not 'claude' or 'openrouter'")
