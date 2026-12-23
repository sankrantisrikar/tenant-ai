"""The model call, behind one interface with two implementations."""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Protocol

from .metering import estimate_tokens


@dataclass
class ModelResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    tokens_estimated: bool


class ModelClient(Protocol):
    def complete(self, system: str, user: str) -> ModelResult: ...


_DOC = re.compile(r'<document id="[^"]*" title="([^"]*)">\n(.*?)\n</document>', re.S)
_QUESTION = re.compile(r"<question>(.*?)</question>", re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOP = {"the", "and", "for", "are", "was", "what", "who", "when", "where", "which", "how",
         "does", "did", "with", "that", "this", "from", "our", "has", "have", "about"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _STOP}


class StubModel:
    """Deterministic offline model. No network, no randomness.

    Summarize: the first sentence of each document.
    Answer: the sentences that share the most keywords with the question.
    Token counts are estimates (4 characters per token), not real tokenizer output.
    """
    name = "stub"

    def __init__(self, latency_ms: int = 0):
        self.latency_ms = latency_ms

    def complete(self, system: str, user: str) -> ModelResult:
        time.sleep(self.latency_ms / 1000)  # simulated model time, 0 unless configured
        docs = _DOC.findall(user)
        question = _QUESTION.search(user)
        if question is None:
            lines = [f"- {title}: {_SENTENCE.split(body.strip())[0]}" for title, body in docs]
            text = "\n".join(lines) or "No documents to summarize."
        else:
            wanted = _words(question.group(1))
            scored = []
            for title, body in docs:
                for sentence in filter(None, (s.strip() for s in _SENTENCE.split(body))):
                    score = len(wanted & _words(sentence + " " + title))
                    if score:
                        scored.append((-score, len(scored), sentence))
            text = " ".join(s for _, _, s in sorted(scored)[:2]) \
                or "The documents do not contain an answer to that question."
        return ModelResult(text=text, input_tokens=estimate_tokens(system + user),
                           output_tokens=estimate_tokens(text), model=self.name,
                           tokens_estimated=True)


class AnthropicModel:
    """Adapter for the `anthropic` SDK. It has never made a real call: no API key was used in
    this project. A test checks it against a faked HTTP answer."""

    def __init__(self, model: str | None = None, max_tokens: int = 512):
        import anthropic  # imported here so the stub path has no SDK dependency

        self.name = model or os.getenv("MODEL", "claude-haiku-5-5")
        self.max_tokens = max_tokens
        self._client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment

    def complete(self, system: str, user: str) -> ModelResult:
        msg = self._client.messages.create(
            model=self.name, max_tokens=self.max_tokens, system=system,
            messages=[{"role": "user", "content": user}])
        text = "".join(block.text for block in msg.content if block.type == "text")
        return ModelResult(text=text, input_tokens=msg.usage.input_tokens,
                           output_tokens=msg.usage.output_tokens, model=self.name,
                           tokens_estimated=False)


def make_model(provider: str, model_name: str, stub_latency_ms: int = 0) -> ModelClient:
    if provider == "stub":
        return StubModel(stub_latency_ms)
    if provider == "anthropic":
        return AnthropicModel(model_name)
    raise ValueError(f"unknown MODEL_PROVIDER '{provider}' (use 'stub' or 'anthropic')")
