from unittest.mock import patch
import httpx
import pytest
from openai.types.chat import ChatCompletionChunk
from agent.llm_client import LLMClient
from agent.model_stream import Completion
from agent.runtime.team import complete


def chunk(delta=None, finish=None, tokens=None):
    return ChatCompletionChunk.model_validate(dict(
        id="response", object="chat.completion.chunk", model="test", created=1,
        choices=[] if delta is None else [dict(index=0, delta=delta, finish_reason=finish)],
        usage=dict(prompt_tokens=10, completion_tokens=4, total_tokens=tokens) if tokens else None))


def test_partial_response_rejected():
    result = Completion()
    result.add(chunk({"content": "部分"}))
    with pytest.raises(RuntimeError):
        result.text()
    result.add(chunk({}, "length"))
    with pytest.raises(RuntimeError):
        result.text()


def test_split_function_call():
    result = Completion()
    result.add(chunk(dict(function_call={"name": "read", "arguments": "{"})))
    result.add(chunk(dict(function_call={"arguments": "}"}), "function_call"))
    assert result.text() == ""
    assert "".join(result.names) == "read" and "".join(result.arguments) == "{}"


@pytest.mark.asyncio
async def test_stream_clients(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    monkeypatch.setenv("LLM_STREAM", "true")
    frames = [chunk({"content": "上"}), chunk({"content": "海"}, "stop"), chunk(tokens=14)]
    payload = "".join("data: " + x.model_dump_json() + "\n\n" for x in frames) + "data: [DONE]\n\n"
    def reply(request):
        assert b'"include_usage":true' in request.content
        return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})
    with patch.object(httpx.HTTPTransport, "handle_request", side_effect=reply):
        result = await LLMClient().chat([{"role":"user", "content":"城市"}])
        assert result["content"] == "上海" and result["total_tokens"] == 14
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=reply):
        assert await complete("test", "城市", 20) == ("上海", 14)


@pytest.mark.asyncio
async def test_no_provider_exception_in_answer(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    client = LLMClient()
    with patch.object(client.client.chat.completions, "create", side_effect=ValueError("secret")):
        result = await client.chat([])
    assert result["error"] == "ValueError" and "secret" not in str(result)
