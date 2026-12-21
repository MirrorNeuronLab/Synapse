"""Provider adapters are isolated from orchestration and never expose credentials."""

from __future__ import annotations

import os
import re
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from .io import MAX_DOCUMENT, SynapsyError, read_json


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    adapter: str
    base_url: str | None = None
    api_key_env: str | None = None
    timeout_seconds: float = 120
    max_output_tokens: int = 8192
    temperature: float | None = None
    extra_body: dict[str, Any] = field(default_factory=dict)
    # Opt-in: "json_object" or "json_schema" where the endpoint supports response_format.
    response_format: str = "none"

    def key(self) -> str | None:
        if self.api_key_env:
            value = os.environ.get(self.api_key_env)
            if not value:
                raise SynapsyError(
                    f"Set the named environment variable {self.api_key_env} before calling the model"
                )
            return value
        return None


def load_model_config(path: Path, selection: str | None = None) -> ModelConfig:
    data = read_json(path)
    providers = data.get("provider")
    if not isinstance(providers, dict) or not providers:
        raise SynapsyError(
            "Model config requires a provider object, as in mn-system-tests model fixtures"
        )
    candidates = []
    for provider, record in providers.items():
        if not isinstance(record, dict) or not isinstance(record.get("models"), dict):
            raise SynapsyError("Each provider requires a models object")
        for model, options in record["models"].items():
            if not isinstance(options, dict):
                raise SynapsyError("Model entries must be objects")
            if selection is None or selection in {model, f"{provider}/{model}"}:
                candidates.append((provider, model, record, options))
    if len(candidates) != 1:
        raise SynapsyError(
            "Select exactly one configured model with --model provider/model-id"
            if candidates
            else "Selected model is not in the config"
        )
    provider, identifier, record, options = candidates[0]
    connection = record.get("options", {})
    if not isinstance(connection, dict):
        raise SynapsyError("Provider options must be an object")
    if "apiKey" in connection or "api_key" in connection:
        raise SynapsyError("Use provider.options.apiKeyEnv, not a literal API key")
    base = connection.get("baseURL")
    if base is not None:
        if not isinstance(base, str):
            raise SynapsyError("baseURL must be a URL string")
        url = urlsplit(base)
        if (
            url.scheme not in {"http", "https"}
            or not url.netloc
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise SynapsyError(
                "baseURL must be an HTTP(S) endpoint without credentials, query, or fragment"
            )
    key_env = connection.get("apiKeyEnv")
    if key_env is not None and (
        not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env)
    ):
        raise SynapsyError("apiKeyEnv must name one environment variable")
    adapter = options.get(
        "adapter", record.get("adapter", "openai-compatible" if base else "litellm")
    )
    if adapter not in {"openai-compatible", "litellm"}:
        raise SynapsyError("Provider adapter must be openai-compatible or litellm")
    if adapter == "openai-compatible" and not base:
        raise SynapsyError("OpenAI-compatible adapters require an explicit baseURL")
    model = options.get(
        "model", identifier if adapter == "openai-compatible" else f"{provider}/{identifier}"
    )
    if not isinstance(model, str) or not model.strip():
        raise SynapsyError("Model routing name must be a nonempty string")
    if (
        adapter == "openai-compatible"
        and model.split("/", 1)[0] in {provider, "openai", "openrouter"}
        and "/" in model
    ):
        model = model.split("/", 1)[1]
    timeout = options.get("timeout_seconds", 120)
    if type(timeout) not in {int, float} or not 0 < timeout <= 3600:
        raise SynapsyError("timeout_seconds must be between 0 and 3600")
    budgets = [
        options[key]
        for key in ("max_output_tokens", "hardware_safe_max_output_tokens")
        if key in options
    ]
    if any(type(value) is not int or not 1 <= value <= 131072 for value in budgets):
        raise SynapsyError("Model token limits must be integers from 1 to 131072")
    extra = options.get("extra_body", {})
    if not isinstance(extra, dict) or set(extra) & {
        "model",
        "messages",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "api_key",
        "apiKey",
        "headers",
        "response_format",
    }:
        raise SynapsyError(
            "extra_body cannot override routing, prompts, token limits, streaming, output format, or credentials"
        )
    response_format = options.get("response_format", "none")
    if response_format not in RESPONSE_FORMATS:
        raise SynapsyError("response_format must be none, json_object or json_schema")
    temperature = options.get("temperature")
    if temperature is not None and (
        type(temperature) not in {int, float} or not 0 <= temperature <= 2
    ):
        raise SynapsyError("temperature must be between 0 and 2")
    return ModelConfig(
        provider,
        model,
        adapter,
        base,
        key_env,
        float(timeout),
        min(budgets) if budgets else 8192,
        temperature,
        extra,
        response_format,
    )


RESPONSE_FORMATS = {"none", "json_object", "json_schema"}


class ModelClient(Protocol):
    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        name: str = "document",
    ) -> str: ...


def response_format(
    config: ModelConfig, schema: dict[str, Any] | None, name: str
) -> dict[str, Any] | None:
    """The configured structured-output request; Synapsy still validates every reply."""
    if config.response_format == "json_object":
        return {"type": "json_object"}
    if config.response_format == "json_schema" and schema is not None:
        # Non-strict: plan documents hold open objects that strict mode cannot express.
        return {
            "type": "json_schema",
            "json_schema": {"name": name, "schema": schema, "strict": False},
        }
    return None


class CompatibleClient:
    def __init__(self, config: ModelConfig, transport: httpx.BaseTransport | None = None):
        self.config = config
        self.transport = transport

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        name: str = "document",
    ) -> str:
        config = self.config
        key = config.key()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        body = {
            **config.extra_body,
            "model": config.model,
            "messages": messages,
            "max_tokens": config.max_output_tokens,
            "stream": False,
        }
        if config.temperature is not None:
            body["temperature"] = config.temperature
        structured = response_format(config, schema, name)
        if structured:
            body["response_format"] = structured
        try:
            with httpx.Client(
                timeout=config.timeout_seconds, transport=self.transport, follow_redirects=False
            ) as client:
                with client.stream(
                    "POST",
                    config.base_url.rstrip("/") + "/chat/completions",
                    headers=headers,
                    json=body,
                ) as response:
                    if response.status_code >= 300:
                        raise SynapsyError(
                            f"Model request failed with HTTP {response.status_code}; response body omitted to protect secrets"
                        )
                    chunks = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_DOCUMENT:
                            raise SynapsyError("Model response exceeds 4 MiB")
                        chunks.append(chunk)
                    from .io import parse_json

                    value = parse_json(b"".join(chunks).decode("utf-8"))
            choice = value["choices"][0]
            if choice.get("finish_reason") == "length":
                raise SynapsyError(
                    "Model response was truncated; raise max_output_tokens within the model's limit"
                )
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise SynapsyError("Model returned no text content")
            return content
        except httpx.HTTPError as exc:
            raise SynapsyError(
                f"Model transport failed ({type(exc).__name__}); no automatic retry was made"
            ) from exc
        except (KeyError, IndexError, TypeError, UnicodeError) as exc:
            raise SynapsyError("Model returned an invalid chat-completions response") from exc


class LiteLLMClient:
    def __init__(self, config: ModelConfig):
        self.config = config

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        name: str = "document",
    ) -> str:
        try:
            import litellm
        except ImportError as exc:
            raise SynapsyError(
                "Install synapsy[llm] for native provider routing through LiteLLM"
            ) from exc
        config = self.config
        key = config.key()
        kwargs = {
            "model": config.model,
            "messages": messages,
            "max_tokens": config.max_output_tokens,
            "timeout": config.timeout_seconds,
            "num_retries": 0,
            "stream": False,
        }
        if config.base_url:
            kwargs["api_base"] = config.base_url
        if key:
            kwargs["api_key"] = key
        if config.temperature is not None:
            kwargs["temperature"] = config.temperature
        if config.extra_body:
            kwargs["extra_body"] = config.extra_body
        structured = response_format(config, schema, name)
        if structured:
            kwargs["response_format"] = structured
        try:
            # Provider libraries sometimes print help or debug text. Keep the
            # CLI's machine-readable stdout independent of provider logging.
            with redirect_stdout(StringIO()):
                response = litellm.completion(**kwargs)
            choice = response.choices[0]
            if choice.finish_reason == "length":
                raise SynapsyError("Model response was truncated; raise max_output_tokens")
            text = choice.message.content
            if not isinstance(text, str) or not text.strip() or len(text.encode()) > MAX_DOCUMENT:
                raise SynapsyError("Model returned empty or oversized text")
            return text
        except SynapsyError:
            raise
        except Exception as exc:
            raise SynapsyError(
                f"Provider request failed ({type(exc).__name__}); provider details omitted to protect credentials"
            ) from exc


def model_client(config: ModelConfig) -> ModelClient:
    return (
        CompatibleClient(config) if config.adapter == "openai-compatible" else LiteLLMClient(config)
    )
