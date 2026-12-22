"""Tests for the Gemini Live connection (against a fake Live session)."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import types

from classes import gemini_backend
from classes.config import parse_config
from classes.gemini_backend import DEFAULT_MODEL, GeminiChat, GeminiClient


class FakeSession:
    """Stands in for a Live session, sending the messages it's given."""

    def __init__(self, messages):
        self.messages, self.turns, self.results = messages, None, []

    async def send_client_content(self, turns, turn_complete):
        self.turns = turns

    async def send_tool_response(self, function_responses):
        self.results.append(function_responses)

    async def receive(self):
        for message in self.messages:
            yield message


def call(name, **args):
    calls = [types.FunctionCall(id="1", name=name, args=args)]
    return types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=calls))


def said(text):
    return types.LiveServerMessage(server_content=types.LiveServerContent(output_transcription=types.Transcription(text=text)))


def run_act(messages, tools, **kwargs):
    """Run GeminiModel.act against a fake session; returns the session, its config and what was said."""
    session, seen, used = FakeSession(messages), [], {}

    @asynccontextmanager
    async def connect(model, config):
        used.update(model=model, config=config)
        yield session

    async def run():
        client = GeminiClient()
        client.genai = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=connect)))
        chat = GeminiChat("be nice")
        chat.add_user_message("hi")
        model = await client.llm.model()
        await model.act(chat, tools, on_message=lambda m: seen.append(m.content[0].text), **kwargs)

    asyncio.run(run())
    return session, used, seen


def test_config_picks_gemini():
    config = parse_config({"ai_backend": "Gemini Live", "gemini": {"model": "gemini-live-1"}})
    assert config.ai_backend == "gemini" and config.backend_name == "Gemini Live"
    assert config.model_name == "gemini-live-1"
    assert parse_config({"ai_backend": "gemini"}).model_name is None


def test_tool_calls_run_and_results_go_back():
    sent = []

    async def send_message(content: str, reply_to: int = 0) -> str:
        """Post your message."""
        sent.append((content, reply_to))
        return "Sent."

    def broken() -> str:
        """Always fails."""
        raise ValueError("oops")

    messages = [call("send_message", content="hey!", reply_to=3.0), call("broken"), call("missing")]
    session, used, seen = run_act(messages, [send_message, broken])
    assert sent == [("hey!", 3)] and seen == []
    assert [r[0].response for r in session.results] == [
        {"output": "Sent."},
        {"error": "oops"},
        {"error": "there's no tool called 'missing'."},
    ]
    assert used["model"] == DEFAULT_MODEL
    declared = used["config"].tools[0].function_declarations
    assert all(d.behavior == types.Behavior.BLOCKING for d in declared)
    assert declared[1].parameters is None  # Gemini rejects empty parameter lists.


def test_spoken_text_comes_from_the_transcript():
    _, _, seen = run_act([said("yeah im"), said(" here")], [])
    assert seen == ["yeah im here"]


def test_rounds_are_limited():
    count = []

    def again() -> str:
        """Do it again."""
        count.append(1)
        return "ok"

    run_act([call("again")] * 10, [again], max_prediction_rounds=3)
    assert len(count) == 3


def test_missing_key_is_explained(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    async def run():
        async with GeminiClient():
            pass

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        asyncio.run(run())


def test_only_png_and_jpeg_images(tmp_path):
    png, webp = tmp_path / "a.jpg", tmp_path / "b.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nrest")
    webp.write_bytes(b"RIFF0000WEBP")
    part = asyncio.run(GeminiClient().prepare_image(png))
    assert part.inline_data.mime_type == "image/png"  # By content, not file name.
    with pytest.raises(ValueError):
        asyncio.run(GeminiClient().prepare_image(webp))


def test_silence_is_an_error(monkeypatch):
    monkeypatch.setattr(gemini_backend, "SILENCE_TIMEOUT_SECONDS", 0.05)

    async def never(self):
        await asyncio.sleep(5)
        yield

    monkeypatch.setattr(FakeSession, "receive", never)
    with pytest.raises(RuntimeError, match="sent nothing"):
        run_act([], [])
