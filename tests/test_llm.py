import json

import httpx
import pytest

from synapsy.io import SynapsyError
from synapsy.llm import CompatibleClient, LiteLLMClient, ModelConfig, load_model_config


def config_file(tmp_path, provider="openai-compatible", model="nvidia/test"):
    value = {
        "provider": {
            provider: {
                "options": {"baseURL": "http://localhost:8000/v1", "apiKeyEnv": "TEST_MODEL_KEY"},
                "models": {
                    model: {
                        "model": "openai/" + model,
                        "timeout_seconds": 600,
                        "max_output_tokens": 16384,
                        "hardware_safe_max_output_tokens": 8192,
                        "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
                    }
                },
            }
        }
    }
    path = tmp_path / "models.json"
    path.write_text(json.dumps(value))
    return path, value


def test_fixture_style_config_and_http_request(tmp_path, monkeypatch):
    path, _ = config_file(tmp_path)
    config = load_model_config(path)
    assert config.model == "nvidia/test"
    assert config.max_output_tokens == 8192
    monkeypatch.setenv("TEST_MODEL_KEY", "private-test-value")

    def handler(request):
        assert request.url == "http://localhost:8000/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer private-test-value"
        body = json.loads(request.content)
        assert body["model"] == "nvidia/test"
        assert body["max_tokens"] == 8192
        assert body["chat_template_kwargs"]["enable_thinking"] is True
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]},
        )

    assert (
        CompatibleClient(config, httpx.MockTransport(handler)).complete(
            [{"role": "user", "content": "hi"}]
        )
        == '{"ok":true}'
    )


def test_openrouter_routing_prefix(tmp_path):
    path, value = config_file(tmp_path, provider="openrouter", model="vendor/model:free")
    value["provider"]["openrouter"]["models"]["vendor/model:free"]["model"] = (
        "openrouter/vendor/model:free"
    )
    path.write_text(json.dumps(value))
    assert load_model_config(path).model == "vendor/model:free"


def test_ambiguous_selection_is_an_error(tmp_path):
    path, value = config_file(tmp_path)
    value["provider"]["openai-compatible"]["models"]["another"] = {}
    path.write_text(json.dumps(value))
    with pytest.raises(SynapsyError, match="Select exactly one"):
        load_model_config(path)
    assert load_model_config(path, "openai-compatible/another").model == "another"


def test_missing_key_fails_before_network(monkeypatch):
    monkeypatch.delenv("TEST_MODEL_KEY", raising=False)
    config = ModelConfig(
        "test", "model", "openai-compatible", "http://localhost/v1", "TEST_MODEL_KEY"
    )
    with pytest.raises(SynapsyError, match="TEST_MODEL_KEY"):
        CompatibleClient(
            config, httpx.MockTransport(lambda request: pytest.fail("network"))
        ).complete([])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, text="private-secret"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(
            200, json={"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}
        ),
    ],
)
def test_errors_are_bounded_and_redacted(response):
    config = ModelConfig("test", "model", "openai-compatible", "http://localhost/v1")
    with pytest.raises(SynapsyError) as error:
        CompatibleClient(config, httpx.MockTransport(lambda request: response)).complete([])
    assert "private-secret" not in str(error.value)


def test_native_providers_route_through_optional_adapter(tmp_path):
    path = tmp_path / "models.json"
    path.write_text(
        json.dumps(
            {
                "provider": {
                    "anthropic": {
                        "options": {"apiKeyEnv": "ANTHROPIC_API_KEY"},
                        "models": {"configured-model": {"max_output_tokens": 4096}},
                    }
                }
            }
        )
    )
    config = load_model_config(path)
    assert config.adapter == "litellm"
    assert config.model == "anthropic/configured-model"


def test_native_adapter_forwards_explicit_config_and_redacts_failures(monkeypatch):
    import sys
    from types import SimpleNamespace

    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop", message=SimpleNamespace(content='{"ok":true}')
                )
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    monkeypatch.setenv("NATIVE_KEY", "private-value")
    config = ModelConfig(
        "vendor",
        "vendor/model",
        "litellm",
        "https://native.example/v1",
        "NATIVE_KEY",
        90,
        5000,
        0.2,
        {"reasoning": {"enabled": False}},
    )
    assert LiteLLMClient(config).complete([]) == '{"ok":true}'
    assert calls[0]["api_key"] == "private-value"
    assert calls[0]["num_retries"] == 0
    assert calls[0]["max_tokens"] == 5000

    def failure(**kwargs):
        raise RuntimeError("private-value")

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=failure))
    with pytest.raises(SynapsyError) as error:
        LiteLLMClient(config).complete([])
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value["provider"]["openai-compatible"]["options"].update(apiKey="secret"),
        lambda value: value["provider"]["openai-compatible"]["options"].update(
            baseURL="https://user:password@host/v1"
        ),
        lambda value: value["provider"]["openai-compatible"]["models"]["nvidia/test"].update(
            extra_body={"messages": []}
        ),
    ],
)
def test_unsafe_config_is_not_accepted(tmp_path, mutation):
    path, value = config_file(tmp_path)
    mutation(value)
    path.write_text(json.dumps(value))
    with pytest.raises(SynapsyError):
        load_model_config(path)


def structured_config(tmp_path, response_format):
    path, value = config_file(tmp_path)
    options = value["provider"]["openai-compatible"]["models"]["nvidia/test"]
    if response_format is not None:
        options["response_format"] = response_format
    path.write_text(json.dumps(value))
    return load_model_config(path)


@pytest.mark.parametrize(
    "setting, expected",
    [
        (None, None),
        ("json_object", {"type": "json_object"}),
        (
            "json_schema",
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "synapsy_plan",
                    "schema": {"type": "object"},
                    "strict": False,
                },
            },
        ),
    ],
)
def test_structured_output_is_opt_in(tmp_path, monkeypatch, setting, expected):
    config = structured_config(tmp_path, setting)
    monkeypatch.setenv("TEST_MODEL_KEY", "value")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        )

    CompatibleClient(config, httpx.MockTransport(handler)).complete(
        [], schema={"type": "object"}, name="synapsy_plan"
    )
    assert bodies[0].get("response_format") == expected


def test_structured_output_setting_is_validated(tmp_path):
    with pytest.raises(SynapsyError, match="response_format"):
        structured_config(tmp_path, "yaml")
    path, value = config_file(tmp_path)
    model = value["provider"]["openai-compatible"]["models"]["nvidia/test"]
    model["extra_body"] = {"response_format": {"type": "text"}}
    path.write_text(json.dumps(value))
    with pytest.raises(SynapsyError, match="output format"):
        load_model_config(path)


@pytest.mark.parametrize(
    "reply",
    [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'Here is the plan:\n\n```\n{"a": 1}\n```\nLet me know.',
        'Sure. {"a": 1} Hope this helps.',
    ],
)
def test_json_document_extraction(reply):
    from synapsy.io import json_document, parse_json

    assert parse_json(json_document(reply)) == {"a": 1}


def test_json_document_rejects_ambiguous_or_duplicate_keys():
    from synapsy.io import json_document, parse_json

    with pytest.raises(SynapsyError, match="several fenced blocks"):
        json_document('```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```')
    with pytest.raises(SynapsyError):
        parse_json(json_document('Plan: {"a": 1, "a": 2}'))
