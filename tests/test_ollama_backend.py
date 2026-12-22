"""Tests for the Ollama connection (against a fake Ollama server)."""

import asyncio

from aiohttp import web

from classes.config import parse_config
from classes.ollama_backend import OllamaChat, OllamaClient, tool_schema


class Tools:
    """Tools like NOVA's."""

    def __init__(self):
        self.sent = []

    async def send_message(self, content: str, reply_to: int = 0) -> str:
        """Post your message in the channel.

        Args:
            content: The message.
            reply_to: The #number of a message to reply to, or 0 for a normal message.
        """
        self.sent.append((content, reply_to))
        return "Sent."

    def save_memory(self, content: str, importance: int = 1) -> str:
        """Save a memory."""
        return f"saved {content} at {importance}"


def test_tool_schema_reads_types_and_docstring():
    schema = tool_schema(Tools().send_message)["function"]
    assert schema["name"] == "send_message"
    assert schema["description"] == "Post your message in the channel."
    props = schema["parameters"]["properties"]
    assert props["content"] == {"type": "string", "description": "The message."}
    assert props["reply_to"]["type"] == "integer"
    assert schema["parameters"]["required"] == ["content"]


def test_config_picks_ollama():
    config = parse_config({"ai_backend": "Ollama", "ollama": {"host": "", "model": "qwen3:8b", "context_length": 4096}})
    assert config.ai_backend == "ollama" and config.backend_name == "Ollama"
    assert config.model_name == "qwen3:8b" and config.ollama_host is None and config.ollama_context_length == 4096
    assert parse_config({}).ai_backend == "lm_studio"


def test_act_runs_tool_calls_until_done():
    async def run():
        requests = []

        async def chat(request):
            body = await request.json()
            requests.append(body)
            if len(requests) == 1:
                calls = [
                    {"function": {"name": "save_memory", "arguments": {"content": "likes cats", "importance": "3"}}},
                    {"function": {"name": "send_message", "arguments": {"content": "hey!"}}},
                ]
                return web.json_response({"message": {"role": "assistant", "content": "", "tool_calls": calls}})
            return web.json_response({"message": {"role": "assistant", "content": "done"}})

        async def version(_request):
            return web.json_response({"version": "0.12.0"})

        app = web.Application()
        app.router.add_post("/api/chat", chat)
        app.router.add_get("/api/version", version)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            tools = Tools()
            seen = []
            async with OllamaClient(f"127.0.0.1:{port}", context_length=2048) as client:
                model = await client.llm.model("test-model")
                convo = OllamaChat("be nice")
                convo.add_user_message("hi", images=["aW1n"])
                await model.act(
                    convo, [tools.send_message, tools.save_memory], on_message=lambda m: seen.append(m.content[0].text)
                )
            assert tools.sent == [("hey!", 0)]
            assert requests[0]["options"]["num_ctx"] == 2048 and requests[0]["messages"][1]["images"] == ["aW1n"]
            results = [m for m in requests[1]["messages"] if m["role"] == "tool"]
            assert results[0] == {"role": "tool", "content": "saved likes cats at 3", "tool_name": "save_memory"}
            assert seen == ["done"]
        finally:
            await runner.cleanup()

    asyncio.run(run())
