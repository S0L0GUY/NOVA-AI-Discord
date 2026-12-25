"""Talks to Lichess, where NOVA plays chess. Needs a LICHESS_TOKEN of a Bot account in .env.

The API is described at https://lichess.org/api.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator, Optional

import aiohttp

LICHESS_URL = "https://lichess.org"

# What NOVA's token has to allow: making a game anyone with the link can join, and playing in it.
SCOPES = ("challenge:write", "bot:play")
TOKEN_URL = f"{LICHESS_URL}/account/oauth/token/create?scopes[]=challenge:write&scopes[]=bot:play&description=NOVA"

# Lichess sends an empty line every few seconds, so this much silence means the connection is gone.
_SILENCE_TIMEOUT_SECONDS = 45
_REQUEST_TIMEOUT_SECONDS = 15


def lichess_token() -> str:
    """Return the Lichess token from .env.

    Returns:
        str: The token, or "" if there isn't one.
    """
    return (os.getenv("LICHESS_TOKEN") or "").strip()


class LichessError(Exception):
    """Lichess refused something."""

    def __init__(self, status: int, message: str):
        """Keep what Lichess answered.

        Args:
            status (int): The HTTP status, like 404.
            message (str): The reason Lichess gave.
        """
        super().__init__(f"Lichess said {status}: {message}")
        self.status = status


class LichessClient:
    """A connection to Lichess as NOVA's account."""

    def __init__(self, token: str, url: str = LICHESS_URL):
        """Set up the connection; it opens on the first request.

        Args:
            token (str): The account's API token.
            url (str): Where Lichess is (tests use their own).
        """
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}
        self._session: Optional[aiohttp.ClientSession] = None
        # Lichess asks for only one request at a time.
        self._one_at_a_time = asyncio.Lock()

    def _open(self) -> aiohttp.ClientSession:
        """Return the open connection, opening it if needed.

        Returns:
            aiohttp.ClientSession: The connection.
        """
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=self._headers)
        return self._session

    async def close(self) -> None:
        """Close the connection."""
        if self._session is not None:
            await self._session.close()

    async def account(self) -> dict:
        """Look up the account the token belongs to.

        Returns:
            dict: The profile, with its "id", "username", "title" and "count" of games.
        """
        return await self._request("GET", "/api/account")

    async def token_scopes(self, token: str) -> set[str]:
        """Look up what a token allows.

        Args:
            token (str): The token.

        Returns:
            set[str]: Scopes like "bot:play" (none if the token doesn't work).
        """
        info = (await self._request("POST", "/api/token/test", data=token)).get(token) or {}
        return {scope.strip() for scope in info.get("scopes", "").split(",") if scope.strip()}

    async def upgrade_to_bot(self) -> None:
        """Turn the account into a Bot account, for good."""
        await self._request("POST", "/api/bot/account/upgrade")

    async def create_game(self, minutes: int, increment: int, color: str) -> tuple[str, str]:
        """Make a casual game anyone with the link can join, with NOVA already in it.

        Args:
            minutes (int): Minutes on each player's clock.
            increment (int): Seconds added after every move.
            color (str): NOVA's color, "white" or "black".

        Returns:
            tuple[str, str]: The game's ID and link.
        """
        clock = {"clock.limit": str(minutes * 60), "clock.increment": str(increment)}
        # She doesn't answer rematch offers on Lichess; people can use the command again.
        challenge = await self._request("POST", "/api/challenge/open", {"rated": "false", "rules": "noRematch", **clock})
        game_id = str(challenge["id"])
        try:
            await self._request("POST", f"/api/challenge/{game_id}/accept", params={"color": color})
        except BaseException:
            await self.cancel(game_id)
            raise
        return game_id, str(challenge["url"])

    async def cancel(self, game_id: str) -> None:
        """Take back a game nobody has joined yet. Does nothing if that fails.

        Args:
            game_id (str): The game's ID.
        """
        try:
            await self._request("POST", f"/api/challenge/{game_id}/cancel")
        except (LichessError, aiohttp.ClientError, asyncio.TimeoutError):
            pass  # The link then stops working by itself after a day.

    async def move(self, game_id: str, move: str) -> None:
        """Play a move.

        Args:
            game_id (str): The game's ID.
            move (str): The move, like "e2e4".
        """
        await self._request("POST", f"/api/bot/game/{game_id}/move/{move}")

    async def tell_game(self, game_id: str, action: str) -> None:
        """Do something in a game other than moving.

        Args:
            game_id (str): The game's ID.
            action (str): "resign", "claim-victory", "draw/yes", "draw/no" or "takeback/yes".
        """
        await self._request("POST", f"/api/bot/game/{game_id}/{action}")

    def events(self) -> AsyncIterator[dict]:
        """Follow what happens to the account, like games starting.

        Returns:
            AsyncIterator[dict]: The events as they happen, and {} every few seconds in between.
        """
        return self._stream("/api/stream/event")

    def game_events(self, game_id: str) -> AsyncIterator[dict]:
        """Follow one game.

        Args:
            game_id (str): The game's ID.

        Returns:
            AsyncIterator[dict]: The whole game first, then every change, and {} every few seconds in between.
        """
        return self._stream(f"/api/bot/game/stream/{game_id}")

    async def _request(self, method: str, path: str, data: Any = None, params: Optional[dict[str, str]] = None) -> dict:
        """Ask Lichess for something.

        Args:
            method (str): "GET" or "POST".
            path (str): What to ask for.
            data (Any): Form fields or text to send.
            params (Optional[dict[str, str]]): Settings for in the address.

        Returns:
            dict: The answer.

        Raises:
            LichessError: If Lichess refuses.
        """
        timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS)
        async with self._one_at_a_time:
            async with self._open().request(method, self._url + path, data=data, params=params, timeout=timeout) as response:
                await _check(response)
                return await response.json(content_type=None) or {}

    async def _stream(self, path: str) -> AsyncIterator[dict]:
        """Read a stream with one JSON object per line.

        Args:
            path (str): What to follow.

        Yields:
            dict: Each object, or {} for an empty line.

        Raises:
            LichessError: If Lichess refuses.
        """
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=_REQUEST_TIMEOUT_SECONDS, sock_read=_SILENCE_TIMEOUT_SECONDS)
        async with self._open().get(self._url + path, timeout=timeout) as response:
            await _check(response)
            async for line in response.content:
                yield json.loads(line) if line.strip() else {}


async def _check(response: aiohttp.ClientResponse) -> None:
    """Raise an error if Lichess refused a request.

    Args:
        response (aiohttp.ClientResponse): The answer.

    Raises:
        LichessError: If it isn't a success.
    """
    if response.status < 400:
        return
    text = await response.text()
    try:
        text = str(json.loads(text)["error"])
    except (ValueError, KeyError, TypeError):
        pass  # Not one of the API's own errors, so show it as it is.
    raise LichessError(response.status, text[:200])
