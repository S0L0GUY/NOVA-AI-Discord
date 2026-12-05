"""Talk to Ollama the same way NOVA talks to LM Studio.

These classes copy the small part of the LM Studio SDK that NOVA uses
(AsyncClient, llm.model(), model.act(), Chat, prepare_image), so the rest of
the bot doesn't need to know which one it's using. Uses Ollama's HTTP API
(/api/chat with tools) through aiohttp, so nothing extra needs installing.
"""

from __future__ import annotations

import base64
import inspect
import json
import re
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

import aiohttp

DEFAULT_HOST = "localhost:11434"

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


class OllamaChat:
    """A conversation to send to Ollama (like lmstudio.Chat)."""

    def __init__(self, system_prompt: str = ""):
        """Start a chat with a system prompt.

        Args:
            system_prompt (str): Instructions for the model, or "" for none.
        """
        self.messages: list[dict] = []
        if system_prompt:
            self.messages.append({"role": "system", "content": system_prompt})

    def add_user_message(self, content: str, images: Optional[list[str]] = None) -> None:
        """Add a user message to the chat.

        Args:
            content (str): The message text.
            images (Optional[list[str]]): Images from OllamaClient.prepare_image (base64).
        """
        message: dict[str, Any] = {"role": "user", "content": content}
        if images:
            message["images"] = list(images)
        self.messages.append(message)


def _docstring_args(fn: Callable) -> tuple[str, dict[str, str]]:
    """Split a Google-style docstring into its summary and Args descriptions.

    Args:
        fn (Callable): The function whose docstring to read.

    Returns:
        tuple[str, dict[str, str]]: The text before the Args section, and each
        argument's name mapped to its description.
    """
    doc = inspect.getdoc(fn) or ""
    summary_lines, args, current, in_args, in_other = [], {}, None, False, False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped in ("Args:", "Arguments:"):
            in_args, in_other = True, False
            continue
        if stripped in ("Returns:", "Raises:", "Yields:", "Examples:", "Note:"):
            in_args, in_other = False, True  # Not shown to the model.
            continue
        if in_other:
            continue
        if in_args:
            match = re.match(r"^(\w+)(?:\s*\([^)]*\))?:\s*(.*)$", stripped)
            if match and line.startswith(("    ", "\t")) and not line.startswith(("        ", "\t\t")):
                current = match.group(1)
                args[current] = match.group(2)
            elif current and stripped:
                args[current] += " " + stripped
        elif not args:
            summary_lines.append(line)
    return "\n".join(summary_lines).strip(), args


def _json_type(annotation: Any) -> str:
    """Map a Python type hint to a JSON schema type.

    Args:
        annotation (Any): A type hint, like ``int`` or ``Optional[str]``.

    Returns:
        str: "string", "integer", "number", "boolean", "array" or "object".
    """
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        options = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _json_type(options[0]) if options else "string"
    return _JSON_TYPES.get(origin or annotation, "string")


def tool_schema(fn: Callable) -> dict:
    """Describe a Python function as an Ollama tool, from its signature and docstring.

    Args:
        fn (Callable): The tool function.

    Returns:
        dict: The tool definition for Ollama's "tools" list.
    """
    target = inspect.unwrap(fn)
    try:
        hints = typing.get_type_hints(target)
    except Exception:
        hints = {}
    summary, arg_docs = _docstring_args(target)
    properties, required = {}, []
    for name, param in inspect.signature(target).parameters.items():
        if name in ("self", "cls") or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        prop: dict[str, Any] = {"type": _json_type(hints.get(name, str))}
        if name in arg_docs:
            prop["description"] = arg_docs[name]
        properties[name] = prop
        if param.default is inspect.Parameter.empty:
            required.append(name)
    return {
        "type": "function",
        "function": {
            "name": fn.__name__,
            "description": summary,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def _coerce_args(fn: Callable, arguments: Any) -> dict:
    """Fix up the model's arguments for a tool call.

    Parses JSON text, drops names the function doesn't take, and converts
    simple types (e.g. "3" to 3 for an int argument).

    Args:
        fn (Callable): The tool function.
        arguments (Any): The arguments the model gave (a dict or JSON text).

    Returns:
        dict: Keyword arguments for the function.
    """
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    target = inspect.unwrap(fn)
    try:
        hints = typing.get_type_hints(target)
    except Exception:
        hints = {}
    params = inspect.signature(target).parameters
    fixed = {}
    for name, value in arguments.items():
        if name not in params:
            continue
        kind = hints.get(name)
        try:
            if kind is int and not isinstance(value, int):
                value = int(float(value))
            elif kind is float and not isinstance(value, (int, float)):
                value = float(value)
            elif kind is str and not isinstance(value, str):
                value = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
            elif kind is bool and not isinstance(value, bool):
                value = str(value).strip().lower() in ("true", "yes", "1")
        except (TypeError, ValueError):
            pass
        fixed[name] = value
    return fixed


def _result_text(result: Any) -> str:
    """Turn a tool's result into text for the model.

    Args:
        result (Any): What the tool returned.

    Returns:
        str: The result as text (JSON for lists and dicts).
    """
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(result)


class OllamaModel:
    """One Ollama model (like an lmstudio LLM handle)."""

    def __init__(self, client: OllamaClient, identifier: str):
        """Wrap a model name.

        Args:
            client (OllamaClient): The connection to Ollama.
            identifier (str): The model's name, like "qwen3:8b".
        """
        self.client = client
        self.identifier = identifier

    async def get_info(self) -> SimpleNamespace:
        """Find out whether the model can see images and use tools.

        Returns:
            SimpleNamespace: With ``vision`` and ``trained_for_tool_use`` (bools), from
            Ollama's list of the model's capabilities.

        Raises:
            RuntimeError: If Ollama returns an error (e.g. the model isn't installed).
        """
        data = await self.client.post("/api/show", {"model": self.identifier})
        capabilities = data.get("capabilities") or []
        return SimpleNamespace(
            vision="vision" in capabilities,
            trained_for_tool_use="tools" in capabilities if capabilities else True,
        )

    async def act(
        self,
        chat: OllamaChat,
        tools: list[Callable],
        max_prediction_rounds: int = 8,
        on_message: Optional[Callable[[Any], None]] = None,
    ) -> None:
        """Let the model reply and call tools, round after round, until it stops calling tools.

        Tool errors are passed back to the model as text instead of raised.

        Args:
            chat (OllamaChat): The conversation; the model's replies and tool results
                are added to it.
            tools (list[Callable]): The tool functions the model may call.
            max_prediction_rounds (int): The most times to ask the model to respond.
            on_message (Optional[Callable[[Any], None]]): Called with each reply that
                has text (shaped like an LM Studio message: ``.role`` and ``.content[i].text``).

        Raises:
            RuntimeError: If Ollama returns an error.
        """
        by_name = {tool.__name__: tool for tool in tools}
        schemas = [tool_schema(tool) for tool in tools]
        for _ in range(max(1, max_prediction_rounds)):
            body: dict[str, Any] = {
                "model": self.identifier,
                "messages": chat.messages,
                "stream": False,
                "options": {"num_ctx": self.client.context_length},
            }
            if schemas:
                body["tools"] = schemas
            data = await self.client.post("/api/chat", body)
            message = data.get("message") or {}
            content = message.get("content") or ""
            calls = message.get("tool_calls") or []

            reply: dict[str, Any] = {"role": "assistant", "content": content}
            if calls:
                reply["tool_calls"] = calls
            chat.messages.append(reply)
            if on_message is not None and content.strip():
                on_message(SimpleNamespace(role="assistant", content=[SimpleNamespace(text=content)]))
            if not calls:
                return

            for call in calls:
                function = call.get("function") or {}
                name = function.get("name", "")
                tool = by_name.get(name)
                if tool is None:
                    result = f"Error: there's no tool called {name!r}."
                else:
                    try:
                        result = tool(**_coerce_args(tool, function.get("arguments")))
                        if inspect.isawaitable(result):
                            result = await result
                    except Exception as error:  # Tell the model, like LM Studio does.
                        result = f"Error: {error}"
                chat.messages.append({"role": "tool", "content": _result_text(result), "tool_name": name})


class _Models:
    def __init__(self, client: OllamaClient):
        """Set up model lookups.

        Args:
            client (OllamaClient): The connection to Ollama.
        """
        self.client = client

    async def model(self, name: Optional[str] = None) -> OllamaModel:
        """Return a model: the named one, the one already loaded, or the first one installed.

        Args:
            name (Optional[str]): The model's name, or None to pick automatically.

        Returns:
            OllamaModel: The model.

        Raises:
            RuntimeError: If no name was given and Ollama has no models installed.
        """
        if name:
            return OllamaModel(self.client, name)
        loaded = (await self.client.get("/api/ps")).get("models") or []
        installed = (await self.client.get("/api/tags")).get("models") or []
        for found in (loaded, installed):
            if found:
                return OllamaModel(self.client, found[0].get("model") or found[0].get("name"))
        raise RuntimeError("Ollama has no models installed. Run e.g. 'ollama pull qwen3:8b' first.")


class OllamaClient:
    """Connection to an Ollama server (like lmstudio.AsyncClient)."""

    def __init__(self, host: Optional[str] = None, context_length: int = 8192):
        """Set up the connection; it opens when used with ``async with``.

        Args:
            host (Optional[str]): "address:port" (optionally with http://), or None
                for localhost:11434.
            context_length (int): How many tokens the model may read (Ollama's num_ctx).
        """
        host = (host or DEFAULT_HOST).strip().rstrip("/")
        self.base_url = host if host.startswith(("http://", "https://")) else f"http://{host}"
        self.api_host = self.base_url.split("://", 1)[1]
        self.context_length = context_length
        self.llm = _Models(self)
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> OllamaClient:
        """Open the HTTP session and check Ollama is reachable.

        Returns:
            OllamaClient: This client.

        Raises:
            aiohttp.ClientError: If Ollama can't be reached.
        """
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10))
        try:
            await self.get("/api/version")
        except Exception:
            await self._session.close()
            raise
        return self

    async def __aexit__(self, *exc_info) -> None:
        """Close the HTTP session.

        Args:
            *exc_info (Any): The exception being raised, if any (ignored).
        """
        if self._session is not None:
            await self._session.close()

    async def get(self, path: str) -> dict:
        """GET an Ollama API endpoint.

        Args:
            path (str): The endpoint, like "/api/tags".

        Returns:
            dict: The JSON response.

        Raises:
            RuntimeError: If Ollama returns an error status.
        """
        assert self._session is not None, "use 'async with OllamaClient()'"
        async with self._session.get(self.base_url + path) as response:
            return await self._read(response, path)

    async def post(self, path: str, body: dict) -> dict:
        """POST to an Ollama API endpoint.

        Args:
            path (str): The endpoint, like "/api/chat".
            body (dict): The JSON body to send.

        Returns:
            dict: The JSON response.

        Raises:
            RuntimeError: If Ollama returns an error status.
        """
        assert self._session is not None, "use 'async with OllamaClient()'"
        async with self._session.post(self.base_url + path, json=body) as response:
            return await self._read(response, path)

    @staticmethod
    async def _read(response: aiohttp.ClientResponse, path: str) -> dict:
        """Read an Ollama response.

        Args:
            response (aiohttp.ClientResponse): The HTTP response.
            path (str): The endpoint, for the error message.

        Returns:
            dict: The JSON response ({} if empty).

        Raises:
            RuntimeError: If the status isn't 200, with Ollama's error message.
        """
        text = await response.text()
        if response.status != 200:
            try:
                text = json.loads(text).get("error", text)
            except ValueError:
                pass
            raise RuntimeError(f"Ollama {path} returned HTTP {response.status}: {text}")
        return json.loads(text) if text else {}

    async def prepare_image(self, path: Path | str) -> str:
        """Read an image to attach to a message.

        Args:
            path (Path | str): The image file.

        Returns:
            str: The image as base64, which is how Ollama takes images.
        """
        return base64.b64encode(Path(path).read_bytes()).decode("ascii")
