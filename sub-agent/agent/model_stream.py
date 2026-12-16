"""Adapter for OpenAI-compatible gateways requiring streamed completions."""
import os


def stream_options():
    if os.getenv("LLM_STREAM", "").lower() in {"1", "true", "yes"}:
        return {"stream": True, "stream_options": {"include_usage": True}}
    return {}


class Completion:
    def __init__(self):
        self.parts = []
        self.names = []
        self.arguments = []
        self.tokens = None
        self.finish = None

    def add(self, chunk):
        if chunk.usage:
            self.tokens = chunk.usage.total_tokens
        for choice in chunk.choices:
            if choice.index != 0:
                continue
            self.finish = choice.finish_reason or self.finish
            delta = choice.delta
            if delta.content:
                self.parts.append(delta.content)
            if delta.function_call:
                self.names.append(delta.function_call.name or "")
                self.arguments.append(delta.function_call.arguments or "")

    def text(self):
        if self.finish not in {"stop", "function_call"}:
            raise RuntimeError("模型响应未完整结束")
        return "".join(self.parts)
