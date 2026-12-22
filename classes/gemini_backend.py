"""Talk to Google's Gemini Live API the same way NOVA talks to LM Studio.

These classes copy the small part of the LM Studio SDK that NOVA uses
(AsyncClient, llm.model(), model.act(), Chat, prepare_image), like
ollama_backend.py does, so the rest of the bot doesn't need to know which one
it's using. Needs ``pip install google-genai`` and a GEMINI_API_KEY in .env.

Live models always answer out loud. NOVA's messages come from her send_message
tool, which gets normal text, so the audio is thrown away. Anything she says
without using a tool is read from Gemini's transcript of the audio.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

from classes.ollama_backend import _coerce_args, _result_text, tool_schema

# Available on the free tier, and allows typed (not spoken) conversations.
DEFAULT_MODEL = "gemini-4-live"

# Give up on a session if Gemini sends nothing at all for this long.
SILENCE_TIMEOUT_SECONDS = 60


def api_key() -> str:
    """Return the Gemini API key from .env.

    Returns:
        str: The key, or "" if there isn't one.
    """
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def _image_type(data: bytes) -> Optional[str]:
    """Find an image's type from its first bytes (file names can be wrong).

    Args:
        data (bytes): The image file's contents.

    Returns:
        Optional[str]: "image/png" or "image/jpeg", or None for anything else.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def _declaration(tool: Callable) -> types.FunctionDeclaration:
    """Describe a Python function as a Gemini tool, from its signature and docstring.

    Args:
        tool (Callable): The tool function.

    Returns:
        types.FunctionDeclaration: The tool definition.
    """
    function = tool_schema(tool)["function"]
    parameters = function["parameters"]
    return types.FunctionDeclaration(
        name=function["name"],
        description=function["description"],
        # Gemini rejects an object without properties, so leave it out.
        parameters=types.Schema.model_validate(parameters) if parameters["properties"] else None,
        # Wait for each tool's result. By default Live models keep talking meanwhile.
        behavior=types.Behavior.BLOCKING,
    )


class GeminiChat:
    """A conversation to send to Gemini (like lmstudio.Chat)."""

    def __init__(self, system_prompt: str = ""):
        """Start a chat with a system prompt.

        Args:
            system_prompt (str): Instructions for the model, or "" for none.
        """
        self.system_prompt = system_prompt
        self.turns: list[types.Content] = []

    def add_user_message(self, content: str, images: Optional[list[types.Part]] = None) -> None:
        """Add a user message to the chat.

        Args:
            content (str): The message text.
            images (Optional[list[types.Part]]): Images from GeminiClient.prepare_image.
        """
        self.turns.append(types.Content(role="user", parts=[*(images or []), types.Part(text=content)]))


class GeminiModel:
    """One Gemini Live model (like an lmstudio LLM handle)."""

    def __init__(self, client: GeminiClient, identifier: str):
        """Wrap a model name.

        Args:
            client (GeminiClient): The connection to Gemini.
            identifier (str): The model's name, like "gemini-4-live".
        """
        self.client = client
        self.identifier = identifier

    async def get_info(self) -> SimpleNamespace:
        """Say what the model can do. Every conversational Live model sees images and uses tools.

        Returns:
            SimpleNamespace: With ``vision`` and ``trained_for_tool_use`` (bools).
        """
        return SimpleNamespace(vision=True, trained_for_tool_use=True)

    async def act(
        self,
        chat: GeminiChat,
        tools: list[Callable],
        max_prediction_rounds: int = 8,
        on_message: Optional[Callable[[Any], None]] = None,
    ) -> None:
        """Let the model reply and call tools until it finishes its turn.

        Opens a new Live session each time, so nothing carries over between
        channels or DMs. Tool errors are passed back to the model as text
        instead of raised.

        Args:
            chat (GeminiChat): The conversation.
            tools (list[Callable]): The tool functions the model may call.
            max_prediction_rounds (int): The most times the model may call tools.
            on_message (Optional[Callable[[Any], None]]): Called with what the model said
                out loud (shaped like an LM Studio message: ``.role`` and ``.content[i].text``).

        Raises:
            google.genai.errors.APIError: If Gemini refuses the request or the connection drops.
            RuntimeError: If Gemini stops answering.
        """
        by_name = {tool.__name__: tool for tool in tools}
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],  # The only kind Live models support.
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=chat.system_prompt or None,
            tools=[types.Tool(function_declarations=[_declaration(tool) for tool in tools])] if tools else None,
        )
        spoken: list[str] = []
        rounds = 0
        async with self.client.genai.aio.live.connect(model=self.identifier, config=config) as session:
            await session.send_client_content(turns=chat.turns, turn_complete=True)
            messages = session.receive()
            while True:
                try:
                    message = await asyncio.wait_for(anext(messages), SILENCE_TIMEOUT_SECONDS)
                except StopAsyncIteration:
                    break  # The model finished its turn.
                except asyncio.TimeoutError:
                    raise RuntimeError(f"Gemini sent nothing for {SILENCE_TIMEOUT_SECONDS}s") from None

                content = message.server_content
                if content and content.output_transcription and content.output_transcription.text:
                    spoken.append(content.output_transcription.text)
                if message.tool_call and message.tool_call.function_calls:
                    results = [await self._call(by_name, call) for call in message.tool_call.function_calls]
                    rounds += 1
                    if rounds >= max(1, max_prediction_rounds):
                        break
                    await session.send_tool_response(function_responses=results)

        text = "".join(spoken).strip()
        if on_message is not None and text:
            on_message(SimpleNamespace(role="assistant", content=[SimpleNamespace(text=text)]))

    async def _call(self, by_name: dict[str, Callable], call: types.FunctionCall) -> types.FunctionResponse:
        """Run one tool the model asked for.

        Args:
            by_name (dict[str, Callable]): The tools the model may call, by name.
            call (types.FunctionCall): The model's request.

        Returns:
            types.FunctionResponse: The tool's result, or the error as text.
        """
        name = call.name or ""
        tool = by_name.get(name)
        if tool is None:
            response = {"error": f"there's no tool called {name!r}."}
        else:
            try:
                result = tool(**_coerce_args(tool, call.args or {}))
                if inspect.isawaitable(result):
                    result = await result
                response = {"output": _result_text(result)}
            except Exception as error:  # Tell the model, like LM Studio does.
                response = {"error": str(error)}
        return types.FunctionResponse(id=call.id, name=name, response=response)


class _Models:
    def __init__(self, client: GeminiClient):
        """Set up model lookups.

        Args:
            client (GeminiClient): The connection to Gemini.
        """
        self.client = client

    async def model(self, name: Optional[str] = None) -> GeminiModel:
        """Return a model.

        Args:
            name (Optional[str]): The model's name, or None for DEFAULT_MODEL.

        Returns:
            GeminiModel: The model.
        """
        return GeminiModel(self.client, name or DEFAULT_MODEL)


class GeminiClient:
    """Connection to the Gemini API (like lmstudio.AsyncClient)."""

    api_host = "generativelanguage.googleapis.com"

    def __init__(self) -> None:
        """Set up the connection; it opens when used with ``async with``."""
        self.llm = _Models(self)
        self.genai: Any = None

    async def __aenter__(self) -> GeminiClient:
        """Get ready to connect. Each reply opens its own Live session (see GeminiModel.act).

        Returns:
            GeminiClient: This client.

        Raises:
            RuntimeError: If there's no API key in .env.
        """
        key = api_key()
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set in .env. Get a key at https://aistudio.google.com/apikey and restart the bot"
            )
        # The Live API is only in v1beta; the SDK uses v1 unless told otherwise.
        self.genai = genai.Client(api_key=key, vertexai=False, http_options=types.HttpOptions(api_version="v1beta"))
        return self

    async def __aexit__(self, *exc_info) -> None:
        """Close the connection.

        Args:
            *exc_info (Any): The exception being raised, if any (ignored).
        """
        if self.genai is not None:
            await self.genai.aio.aclose()

    async def prepare_image(self, path: Path | str) -> types.Part:
        """Read an image so it can be attached to a message.

        Args:
            path (Path | str): The image file.

        Returns:
            types.Part: The image, ready for GeminiChat.add_user_message.

        Raises:
            ValueError: If it isn't a PNG or JPEG, the only kinds Live models take.
        """
        data = await asyncio.to_thread(Path(path).read_bytes)
        mime_type = _image_type(data)
        if mime_type is None:
            raise ValueError("Gemini Live only takes PNG and JPEG images")
        return types.Part(inline_data=types.Blob(data=data, mime_type=mime_type))
