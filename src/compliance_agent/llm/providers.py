"""LLM backends behind one interface: ``call(prompt, schema, doc, web=False) -> Reply``.

# ported from legacy providers.py
"""

from __future__ import annotations

import base64
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

import requests

from compliance_agent.config import ProfileConfig
from compliance_agent.llm import credentials

# Fixed filename sent to OpenAI so real client document names are never exposed.
SENT_NAME = "document.pdf"


@dataclass(frozen=True)
class Doc:
    """Input document passed to an AI provider."""

    pdf: Path
    text: str | None = None
    tag: str = ""


@dataclass(frozen=True)
class Reply:
    """Raw reply and usage metrics returned by an AI provider or cache."""

    raw: str
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    web_calls: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    warnings: tuple[str, ...] = ()
    incomplete: bool = False
    timing: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class OllamaModelInfo:
    """Metadata for one locally installed Ollama model from ``/api/tags``."""

    name: str
    size: int = 0
    params: str = ""
    quant: str = ""
    embedding: bool = False


class ProviderError(Exception):
    """Raised when a provider call fails (``fatal=True`` stops the whole run)."""

    def __init__(self, msg: str, *, fatal: bool = False) -> None:
        super().__init__(msg)
        self.fatal = fatal


class Provider(Protocol):
    """Interface implemented by every AI backend (mock, Ollama, OpenAI)."""

    def call(self, prompt: str, schema: dict, doc: Doc, web: bool = False) -> Reply:
        """Execute one model call and return a ``Reply``."""


def _user_text(prompt: str, doc: Doc) -> str:
    if not doc.text:
        return prompt
    return f"{prompt}\n\nDOCUMENT TEXT:\n{doc.text}"


# ---------------------------------------------------------------- Ollama (local)
def is_embedding_model(name: str, family: str = "") -> bool:
    """Heuristic identifying embedding-only Ollama models that cannot generate JSON."""
    lower = name.casefold()
    return "embed" in lower or lower.startswith("bge") or "bert" in family.casefold()


def ollama_models(
    profile: ProfileConfig,
    timeout: float = 3.0,
) -> tuple[list[OllamaModelInfo], str]:
    """Query ``{host}/api/tags`` and return ``(sorted_models, error_message)``."""
    host = (profile.host or "http://localhost:11434").rstrip("/")
    try:
        resp = requests.get(f"{host}/api/tags", timeout=timeout)
    except requests.RequestException:
        return [], f"Ollama not running ({host})"
    if resp.status_code != 200:
        return [], f"Ollama answered HTTP {resp.status_code}"
    try:
        items = resp.json().get("models") or []
    except ValueError:
        return [], "Ollama's answer wasn't readable"

    out: list[OllamaModelInfo] = []
    for item in items:
        details = item.get("details") or {}
        name = item.get("name") or item.get("model")
        if name:
            out.append(
                OllamaModelInfo(
                    name=str(name),
                    size=int(item.get("size") or 0),
                    params=str(details.get("parameter_size") or ""),
                    quant=str(details.get("quantization_level") or ""),
                    embedding=is_embedding_model(str(name), str(details.get("family") or "")),
                )
            )
    return sorted(out, key=lambda m: m.name.casefold()), ""


def ollama_timing(data: Mapping[str, Any]) -> dict[str, float]:
    """Convert Ollama nanosecond durations to seconds (``load``, ``read``, ``write``)."""
    out: dict[str, float] = {}
    for key, field_name in (
        ("load", "load_duration"),
        ("read", "prompt_eval_duration"),
        ("write", "eval_duration"),
    ):
        val = data.get(field_name)
        if val:
            out[key] = round(int(val) / 1e9, 1)
    return out


def timing_text(
    timing: Mapping[str, float],
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> str:
    """Format Ollama timing split as ``'load 2 s, read 31 s (...), write 241 s (...)'``."""
    parts: list[str] = []
    for key, toks in (("load", 0), ("read", input_tokens), ("write", output_tokens)):
        secs = timing.get(key)
        if secs is None:
            continue
        rate = f" ({toks / secs:.1f} tokens/s)" if toks and secs > 0 else ""
        parts.append(f"{key} {secs:.0f} s{rate}")
    return ", ".join(parts)


class OllamaProvider:
    """Local Ollama ``/api/chat`` provider with structured JSON schema and ``num_ctx``."""

    def __init__(self, profile: ProfileConfig) -> None:
        self.profile = profile
        self.host = (profile.host or "http://localhost:11434").rstrip("/")
        self.model = profile.model
        self.num_ctx = profile.num_ctx or 16384

    def _post(self, body: dict[str, Any]) -> requests.Response:
        timeout_s = self.profile.timeout_s or 1800
        try:
            return requests.post(
                f"{self.host}/api/chat",
                json=body,
                timeout=timeout_s,
            )
        except requests.Timeout as exc:
            raise ProviderError(
                f"Ollama timed out after {timeout_s}s at {self.host} – try increasing timeout_s or retrying this file.",
                fatal=False,
            ) from exc
        except requests.ConnectionError as exc:
            raise ProviderError(
                f"Could not reach Ollama at {self.host}. Is it running? (try: ollama list)",
                fatal=True,
            ) from exc
        except requests.RequestException as exc:
            raise ProviderError(f"Ollama request failed ({exc}).", fatal=False) from exc

    def call(self, prompt: str, schema: dict, doc: Doc, web: bool = False) -> Reply:
        if doc.text is None:
            raise ProviderError('Ollama needs extracted text – set pdf_mode = "text" for this profile.')
        if web:
            raise ProviderError("--web is not available for local models.")

        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": _user_text(prompt, doc)}],
            "format": schema,
            "stream": False,
            "options": {"num_ctx": self.num_ctx, "temperature": self.profile.temperature},
            "think": bool(self.profile.think),
        }

        t0 = time.time()
        resp = self._post(body)
        if resp.status_code == 400 and "think" in body and "think" in resp.text.lower():
            # Older/non-thinking Ollama models reject the ``think`` field: retry without it.
            body.pop("think")
            resp = self._post(body)
        if resp.status_code != 200:
            raise ProviderError(
                f"Ollama returned HTTP {resp.status_code}: {resp.text[:500]}",
                fatal=resp.status_code == 404,
            )

        data = resp.json()
        input_tokens = int(data.get("prompt_eval_count") or 0)
        output_tokens = int(data.get("eval_count") or 0)
        warnings: list[str] = []
        incomplete = False

        if input_tokens >= self.num_ctx - 64:
            incomplete = True
            warnings.append(
                f"prompt used {input_tokens} of {self.num_ctx} context tokens – the end of the "
                "input was probably cut off. Raise num_ctx in settings.toml."
            )
        if data.get("done_reason") == "length":
            incomplete = True
            warnings.append("the model stopped because it ran out of context – output is probably incomplete.")

        return Reply(
            raw=str(data.get("message", {}).get("content", "")),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            seconds=round(time.time() - t0, 1),
            warnings=tuple(warnings),
            incomplete=incomplete,
            timing=ollama_timing(data),
        )


# ---------------------------------------------------------------- OpenAI (Responses API)
def api_key(profile: ProfileConfig) -> str | None:
    """Look up the API key in Credential Manager first, then the profile's env variable."""
    env_name = profile.api_key_env or "OPENAI_API_KEY"
    return credentials.get(env_name) or os.environ.get(env_name) or None


def key_source(profile: ProfileConfig) -> str:
    """Return ``'saved'``, ``'environment'``, or ``''`` for where the key comes from."""
    env_name = profile.api_key_env or "OPENAI_API_KEY"
    if credentials.get(env_name):
        return "saved"
    if os.environ.get(env_name):
        return "environment"
    return ""


class OpenAIResponsesProvider:
    """OpenAI Responses API provider with strict JSON schema and PDF/text input."""

    def __init__(self, profile: ProfileConfig, *, client: Any = None) -> None:
        self.profile = profile
        self.model = profile.model
        if self.model == "CHANGE-ME" or not self.model:
            raise ProviderError("Set the model id for this profile in settings.toml.", fatal=True)
        if client is not None:
            self.client = client
        else:
            import openai

            env_name = profile.api_key_env or "OPENAI_API_KEY"
            key = api_key(profile)
            if not key:
                raise ProviderError(
                    f"No API key: set one in the window (Settings → Set API key…) or in the "
                    f"environment variable {env_name}.",
                    fatal=True,
                )
            self.client = openai.OpenAI(api_key=key, timeout=profile.timeout_s or 600)

    def call(self, prompt: str, schema: dict, doc: Doc, web: bool = False) -> Reply:
        import openai

        content: list[dict[str, Any]] = []
        if doc.text is None:
            b64 = base64.b64encode(doc.pdf.read_bytes()).decode("ascii")
            content.append({
                "type": "input_file",
                "filename": SENT_NAME,
                "file_data": f"data:application/pdf;base64,{b64}",
            })
        content.append({"type": "input_text", "text": _user_text(prompt, doc)})

        kwargs: dict[str, Any] = {
            "model": self.model,
            "input": [{"role": "user", "content": content}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "extraction",
                    "schema": schema,
                    "strict": True,
                }
            },
        }
        if web:
            kwargs["tools"] = [{"type": self.profile.web_search_tool or "web_search"}]

        t0 = time.time()
        try:
            resp = self.client.responses.create(**kwargs)
        except openai.AuthenticationError as exc:
            raise ProviderError(
                "OpenAI refused the API key (expired, revoked or mistyped). Create a new key at "
                f"platform.openai.com and set it with Settings → Set API key… in the window. ({exc})",
                fatal=True,
            ) from exc
        except (openai.PermissionDeniedError, openai.NotFoundError) as exc:
            raise ProviderError(
                f"API call failed – check the model id in settings.toml and that this key may use it: {exc}",
                fatal=True,
            ) from exc
        except Exception as exc:
            raise ProviderError(f"API call failed: {exc}") from exc

        usage = resp.usage
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        cached_tokens = int(
            getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0
        )
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        web_calls = sum(1 for o in (resp.output or []) if getattr(o, "type", "") == "web_search_call")
        cost = round(
            (input_tokens - cached_tokens) / 1e6 * self.profile.price_input_per_m
            + cached_tokens / 1e6 * self.profile.price_cached_per_m
            + output_tokens / 1e6 * self.profile.price_output_per_m
            + web_calls * self.profile.price_web_per_call,
            5,
        )
        status = getattr(resp, "status", "completed")
        incomplete = status != "completed"
        reason = getattr(getattr(resp, "incomplete_details", None), "reason", "") or ""
        warnings = (
            (
                f"response status was {status}"
                + (f" ({reason})" if reason else "")
                + " – output was cut off and may be missing requirements.",
            )
            if incomplete
            else ()
        )
        return Reply(
            raw=resp.output_text or "",
            input_tokens=input_tokens,
            cached_tokens=cached_tokens,
            output_tokens=output_tokens,
            web_calls=web_calls,
            seconds=round(time.time() - t0, 1),
            cost_usd=cost,
            warnings=warnings,
            incomplete=incomplete,
        )


def check_key(profile: ProfileConfig, *, client: Any = None) -> str:
    """Verify the OpenAI key and model access with one free ``models.retrieve`` request."""
    import openai

    prov = OpenAIResponsesProvider(profile, client=client)
    try:
        prov.client.models.retrieve(prov.model)
    except openai.AuthenticationError as exc:
        raise ProviderError(
            f"OpenAI refused the API key (expired, revoked or mistyped). ({exc})",
            fatal=True,
        ) from exc
    except (openai.PermissionDeniedError, openai.NotFoundError) as exc:
        raise ProviderError(
            f"The key works, but not for model {prov.model!r} – check the model id in settings.toml "
            f"and the key's project. ({exc})",
            fatal=True,
        ) from exc
    except Exception as exc:
        raise ProviderError(f"Couldn't reach OpenAI to check the key: {exc}") from exc
    return f"OpenAI accepted the API key for model {prov.model}."


# ---------------------------------------------------------------- test double
class MockProvider:
    """Reads canned JSON replies from ``mock_dir/<stem>[.<tag>].json``."""

    def __init__(self, mock_dir: Path) -> None:
        self.dir = Path(mock_dir)

    def call(self, prompt: str, schema: dict, doc: Doc, web: bool = False) -> Reply:
        filename = f"{doc.pdf.stem}.{doc.tag}.json" if doc.tag else f"{doc.pdf.stem}.json"
        target = self.dir / filename
        if not target.is_file():
            raise ProviderError(f"mock reply {target} not found")
        return Reply(raw=target.read_text(encoding="utf-8"))


def make_provider(profile: ProfileConfig, *, mock_dir: Path | None = None) -> Provider:
    """Instantiate the provider configured by ``profile``."""
    if profile.provider == "mock":
        chosen_dir = mock_dir or (Path(profile.mock_dir) if profile.mock_dir else Path("tests/mock"))
        return MockProvider(chosen_dir)
    if profile.provider == "ollama":
        return OllamaProvider(profile)
    if profile.provider == "openai":
        return OpenAIResponsesProvider(profile)
    raise ProviderError(f"Unknown provider {profile.provider!r} in settings.toml", fatal=True)
