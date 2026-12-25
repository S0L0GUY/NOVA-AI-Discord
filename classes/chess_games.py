"""NOVA's chess games: people get a link from /chess_with_nova and play her on Lichess."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

import aiohttp
import chess

from classes.chess_brain import LEVELS, MATE_SOON
from classes.lichess import LichessClient, LichessError, lichess_token
from classes.mood import Status
from classes.sleep import SleepState
from constants import PROJECT_DIR

if TYPE_CHECKING:
    from classes.ai_agent import NovaAgent

log = logging.getLogger(__name__)

# How long a link works before she gives up on someone joining.
JOIN_MINUTES = 10
# The longest she thinks about a move, and how much longer her chess brain may take to start.
_MAX_THINKING_SECONDS = 4.0
_BRAIN_START_SECONDS = 15.0
# How often she tries to get back into a game after losing the connection.
_MAX_RECONNECTS = 8

_NETWORK_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError)
_ENDINGS = {
    "mate": "by checkmate",
    "resign": "by resignation",
    "outoftime": "on time",
    "timeout": "because the other player left",
    "stalemate": "by stalemate",
}


class ChessError(Exception):
    """Why someone can't play right now, in words they can read."""


@dataclass
class ChessGame:  # pylint: disable=too-many-instance-attributes  # Everything about one game.
    """One game, from the link being made until it's over."""

    id: str
    url: str
    user_id: int
    username: str
    channel_id: Optional[int]  # None when it was started in a DM.
    color: chess.Color  # NOVA's.
    level: str
    made: float = field(default_factory=time.monotonic)
    task: Optional[asyncio.Task] = None  # Set once someone has joined.
    board: chess.Board = field(default_factory=chess.Board)
    score: Optional[int] = None  # How good she thinks her position is, in hundredths of a pawn.
    answered: Optional[str] = None  # The moves she already played an answer to.
    claim_at: Optional[float] = None  # When she can claim the win because the other player left.

    @property
    def in_dm(self) -> bool:
        """Return whether it was started in a DM.

        Returns:
            bool: True if it was.
        """
        return self.channel_id is None

    def describe(self) -> str:
        """Describe the game for NOVA's prompt, so she can talk about it.

        Returns:
            str: One line.
        """
        board, mine = self.board, chess.COLOR_NAMES[self.color]
        parts = [f"You're playing chess with @{self.username} on Lichess right now. You're {mine}."]
        if not board.move_stack:
            return f"{parts[0]} Nobody has moved yet."
        replay = chess.Board()
        moves = [replay.san_and_push(move) for move in board.move_stack]
        first = max(0, len(moves) - 6)
        shown = [f"{'white' if (first + i) % 2 == 0 else 'black'} {move}" for i, move in enumerate(moves[first:])]
        parts.append(f"It's move {board.fullmove_number}. The last moves: {', '.join(shown)}.")
        parts.append(_material(board, self.color))
        if self.score is not None:
            parts.append(f"You think {_feeling(self.score)}.")
        parts.append("It's your turn." if board.turn == self.color else "It's their turn.")
        return " ".join(parts)


class ChessGames:
    """Makes games on Lichess and plays them."""

    def __init__(
        self,
        agent: NovaAgent,
        client: Optional[LichessClient] = None,
        think: Optional[Callable[[ChessGame, float], Awaitable[tuple[str, int]]]] = None,
    ):
        """Set up without connecting.

        Args:
            agent (NovaAgent): NOVA, for her settings, sleep state, status and chats.
            client (Optional[LichessClient]): The connection to Lichess, or None to use the token in .env.
            think (Optional[Callable[[ChessGame, float], Awaitable[tuple[str, int]]]]): Picks a move
                (see think_about), for tests.
        """
        self.agent = agent
        self.games: dict[str, ChessGame] = {}
        self._client = client
        self._think = think or think_about
        self._account_id: Optional[str] = None
        self._listener: Optional[asyncio.Task] = None
        self._talking: set[asyncio.Task] = set()
        self._inviting = asyncio.Lock()

    # ----- Starting a game --------------------------------------------------

    async def invite(  # pylint: disable=too-many-arguments
        self, user_id: int, username: str, channel_id: Optional[int], *, level: str, minutes: int, color: str
    ) -> ChessGame:
        """Make a game for someone, or return the one they already have.

        Args:
            user_id (int): Who wants to play.
            username (str): Their Discord username.
            channel_id (Optional[int]): Where they asked, or None in a DM.
            level (str): How well she plays: "easy", "normal" or "hard".
            minutes (int): Minutes on each player's clock.
            color (str): The color they want: "white", "black" or "random".

        Returns:
            ChessGame: The game; they join it with its link.

        Raises:
            ChessError: If she can't play right now.
        """
        config = self.agent.config.get()
        if not config.chess_enabled:
            raise ChessError("chess is turned off rn")
        async with self._inviting:
            self._drop_expired()
            for game in self.games.values():
                if game.user_id == user_id:
                    return game
            if self.agent.sleep.state == SleepState.ASLEEP:
                raise ChessError("NOVA's asleep. @mention her to wake her up, then try again")
            if len(self.games) >= config.chess_max_games:
                raise ChessError(f"im already in {len(self.games)} games, wait till one's done")
            if color not in ("white", "black"):
                color = self.agent.rng.choice(("white", "black"))
            mine = chess.BLACK if color == "white" else chess.WHITE
            game_id, url = await self._create(minutes, config.chess_increment_seconds, mine)
            game = ChessGame(game_id, url, user_id, username, channel_id, mine, level)
            self.games[game_id] = game
        log.info("NOVA made a chess game for @%s: %s", username, url)
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._wait_for_players())
        return game

    async def _create(self, minutes: int, increment: int, color: chess.Color) -> tuple[str, str]:
        """Make a game on Lichess.

        Args:
            minutes (int): Minutes on each player's clock.
            increment (int): Seconds added after every move.
            color (chess.Color): NOVA's color.

        Returns:
            tuple[str, str]: The game's ID and link.

        Raises:
            ChessError: If it didn't work.
        """
        try:
            client = await self._connect()
            return await client.create_game(minutes, increment, chess.COLOR_NAMES[color])
        except LichessError as error:
            log.error("Couldn't make a chess game: %s", error)
            if error.status == 429:
                raise ChessError("lichess says im going too fast, try again in a minute") from error
            if error.status in (401, 403):
                raise ChessError("lichess won't let me in. The LICHESS_TOKEN needs fixing, see the README") from error
            raise ChessError("lichess didn't let me make a game, try again later") from error
        except _NETWORK_ERRORS as error:
            log.warning("Couldn't reach Lichess: %r", error)
            raise ChessError("can't reach lichess rn, try again later") from error

    async def _connect(self) -> LichessClient:
        """Connect to Lichess, checking the account the first time.

        Returns:
            LichessClient: The connection.

        Raises:
            ChessError: If there's no token or it isn't a Bot account.
        """
        if self._client is None:
            token = lichess_token()
            if not token:
                raise ChessError("chess isn't set up yet. Whoever runs me needs a LICHESS_TOKEN in .env, see the README")
            self._client = LichessClient(token)
        if self._account_id is None:
            account = await self._client.account()
            if account.get("title") != "BOT":
                raise ChessError("my lichess account isn't a Bot account yet. Whoever runs me: run setup_lichess.py")
            self._account_id = account["id"]
            log.info("Connected to Lichess as %s", account.get("username"))
        return self._client

    def _drop_expired(self) -> None:
        """Take back links nobody used in time."""
        for game in list(self.games.values()):
            if game.task is None and time.monotonic() - game.made > JOIN_MINUTES * 60:
                log.info("@%s didn't join the chess game, so NOVA took it back.", game.username)
                del self.games[game.id]
                if self._client is not None:
                    self._in_background(self._client.cancel(game.id))

    async def _wait_for_players(self) -> None:
        """Watch Lichess until everyone with a link has joined or run out of time."""
        assert self._client is not None
        failures = 0
        while self._waiting_for_someone():
            problem: Optional[Exception] = None
            try:
                async with aclosing(self._client.events()) as events:  # type: ignore[type-var]
                    async for event in events:
                        failures = 0
                        # Games that already started are sent again after a reconnect, so none are missed.
                        if event.get("type") == "gameStart":
                            self._start(str(event["game"].get("gameId") or event["game"].get("id")))
                        if not self._waiting_for_someone():
                            return
            except (LichessError, *_NETWORK_ERRORS) as error:
                log.warning("Lost the connection to Lichess: %r", error)
                problem = error
            failures += 1
            await asyncio.sleep(_wait_time(problem, failures))

    def _waiting_for_someone(self) -> bool:
        """Check whether any link hasn't been used yet.

        Returns:
            bool: True if there is one.
        """
        self._drop_expired()
        return any(game.task is None for game in self.games.values())

    def _start(self, game_id: str) -> None:
        """Start playing, now that someone has joined.

        Args:
            game_id (str): The game's ID.
        """
        game = self.games.get(game_id)
        if game is None or game.task is not None:
            return
        log.info("@%s joined the chess game %s", game.username, game.url)
        game.task = asyncio.create_task(self._play(game))
        config, status = self.agent.config.get(), self.agent.status
        if config.status_enabled and self.agent.sleep.state != SleepState.ASLEEP:
            now = datetime.now()
            status.set(
                Status("chess", kind="playing"), now, config.status_change_minutes_min, config.status_change_minutes_max
            )
            self.agent.update_presence()

    # ----- Playing ----------------------------------------------------------

    async def _play(self, game: ChessGame) -> None:
        """Play a game until it's over.

        Args:
            game (ChessGame): The game.
        """
        assert self._client is not None
        failures = 0
        try:
            while failures <= _MAX_RECONNECTS:
                error: Optional[Exception] = None
                try:
                    async with aclosing(self._client.game_events(game.id)) as events:  # type: ignore[type-var]
                        async for event in events:
                            failures = 0
                            if await self._handle(game, event):
                                return
                except (LichessError, *_NETWORK_ERRORS) as problem:
                    error = problem
                    if isinstance(error, LichessError) and error.status in (400, 401, 403, 404):
                        log.error("NOVA can't play the chess game %s: %s", game.url, error)
                        return
                failures += 1
                log.warning("Lost the connection to the chess game %s: %r", game.url, error)
                game.answered = None  # Her last move may not have arrived.
                await asyncio.sleep(_wait_time(error, failures))
            log.error("NOVA gave up on the chess game %s: she couldn't reconnect.", game.url)
        except Exception as error:
            log.exception("NOVA's chess game %s broke: %r", game.url, error)
        finally:
            self.games.pop(game.id, None)

    async def _handle(self, game: ChessGame, event: dict) -> bool:
        """React to something that happened in a game.

        Args:
            game (ChessGame): The game.
            event (dict): What happened.

        Returns:
            bool: True if the game is over.
        """
        kind = event.get("type")
        if kind == "opponentGone":
            seconds = event.get("claimWinInSeconds")
            game.claim_at = time.monotonic() + seconds if event.get("gone") and seconds is not None else None
        elif kind == "gameFull":
            game.color = chess.WHITE if event["white"].get("id") == self._account_id else chess.BLACK
            return await self._update(game, event["state"])
        elif kind == "gameState":
            return await self._update(game, event)
        if game.claim_at is not None and time.monotonic() > game.claim_at:
            game.claim_at = None
            await self._tell(game, "claim-victory")
        return False

    async def _update(self, game: ChessGame, state: dict) -> bool:
        """Look at the board after a change, and move if it's her turn.

        Args:
            game (ChessGame): The game.
            state (dict): The game's state from Lichess.

        Returns:
            bool: True if the game is over.
        """
        moves = state["moves"]
        game.board = chess.Board()
        for move in moves.split():
            game.board.push_uci(move)
        if state["status"] not in ("created", "started"):
            self._finish(game, state["status"], state.get("winner"))
            return True

        me, them = ("w", "b") if game.color == chess.WHITE else ("b", "w")
        if state.get(f"{them}takeback"):
            await self._tell(game, "takeback/yes")  # It's a friendly game.
        if state.get(f"{them}draw"):
            fine = game.score is not None and game.score <= 0 and len(game.board.move_stack) >= 20
            await self._tell(game, "draw/yes" if fine else "draw/no")
        # If one of those changed the game, Lichess refuses the move below and sends an update.
        if game.board.turn != game.color or moves == game.answered:
            # Her turn again with the same moves is an old update from while she was thinking.
            game.answered = moves if moves == game.answered else None
            return False
        await self._move(game, state.get(f"{me}time"))
        game.answered = moves
        return False

    async def _move(self, game: ChessGame, time_left: Any) -> None:
        """Think of a move and play it.

        Args:
            game (ChessGame): The game, with her to move.
            time_left (Any): Milliseconds on her clock, if Lichess said.
        """
        assert self._client is not None
        left = time_left / 1000 if isinstance(time_left, (int, float)) else 600.0
        seconds = min(_MAX_THINKING_SECONDS, max(0.2, left / 40))
        started = time.monotonic()
        try:
            move, game.score = await self._think(game, seconds)
        except Exception as error:  # Any move is better than losing on time.
            log.warning("NOVA's chess brain failed, so she's playing a random move: %r", error, exc_info=True)
            move = self.agent.rng.choice(list(game.board.legal_moves)).uci()
        if left > 60:  # Moving instantly would feel like a computer.
            pause = self.agent.rng.uniform(1.0, 3.5) - (time.monotonic() - started)
            await asyncio.sleep(max(0.0, pause))
        try:
            await self._client.move(game.id, move)
        except LichessError as error:
            if error.status != 400:
                raise
            # The game ended or changed while she was thinking; the next update says how.
            log.info("Lichess didn't take NOVA's move %s in %s: %s", move, game.url, error)

    async def _tell(self, game: ChessGame, action: str) -> None:
        """Do something in a game other than moving; if it's refused, just go on.

        Args:
            game (ChessGame): The game.
            action (str): See LichessClient.tell_game.
        """
        assert self._client is not None
        try:
            await self._client.tell_game(game.id, action)
        except LichessError as error:
            log.info("Lichess didn't take %r in %s: %s", action, game.url, error)

    # ----- Talking about it -------------------------------------------------

    def prompt_lines(self, dm_with: Optional[str]) -> list[str]:
        """Tell her how people can play her, and describe her games, for the prompt.

        Games started in a DM only show up in that DM.

        Args:
            dm_with (Optional[str]): The person she's in a DM with, or None in a server.

        Returns:
            list[str]: The lines (nothing if chess is off and she isn't playing).
        """
        lines = [
            game.describe()
            for game in self.games.values()
            if game.task is not None and (not game.in_dm or game.username == dm_with)
        ]
        if lines:
            lines.append("(You move over there by yourself. Only bring chess up when it fits, and never make up moves.)")
        if self.agent.config.get().chess_enabled and lichess_token():
            lines.append(
                "You play chess on Lichess. The only way to start a game with you is Discord's /chess_with_nova command "
                "(typing /chess brings it up). If someone wants to play you, or types the command wrong, tell them that."
            )
        return lines

    def _finish(self, game: ChessGame, status: str, winner: Optional[str]) -> None:
        """Let her say something about how a game went.

        Args:
            game (ChessGame): The game.
            status (str): How it ended, from Lichess.
            winner (Optional[str]): "white" or "black", or None if nobody won.
        """
        log.info("The chess game %s with @%s is over: %s, winner %s", game.url, game.username, status, winner)
        if status in ("aborted", "noStart") or len(game.board.move_stack) < 2:
            return  # They never really played.
        if winner is None:
            result = "It was a draw"
        else:
            result = "You won" if winner == chess.COLOR_NAMES[game.color] else "You lost"
        ending = f" {_ENDINGS[status]}" if status in _ENDINGS else ""
        self._in_background(
            self._talk(
                game,
                f"(Your chess game with @{game.username} on Lichess just ended. {result}{ending}, "
                f"after {(len(game.board.move_stack) + 1) // 2} moves. {_material(game.board, game.color)} "
                "Say something to them about it with send_message, short, like you would to a friend. "
                "Don't make up things that happened in the game.)",
            )
        )

    async def _talk(self, game: ChessGame, situation: str) -> None:
        """Say something where the game was started.

        Args:
            game (ChessGame): The game.
            situation (str): What she should say something about.
        """
        if self.agent.resolve_channel is None or self.agent.sleep.state == SleepState.ASLEEP:
            return
        channel = await self.agent.resolve_channel(game.channel_id, game.user_id if game.in_dm else None)
        if channel is not None:
            await self.agent.speak_up(channel, situation)

    def _in_background(self, work: Any) -> None:
        """Do something without waiting for it.

        Args:
            work (Any): The coroutine to run.
        """
        task = asyncio.create_task(work)
        self._talking.add(task)
        task.add_done_callback(self._talking.discard)

    async def close(self) -> None:
        """Stop playing: resign her games and take back unused links, so nobody is left waiting."""
        games, self.games = list(self.games.values()), {}
        tasks = [task for task in (self._listener, *self._talking, *(game.task for game in games)) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is None:
            return
        try:
            async with asyncio.timeout(5):
                for game in games:
                    if game.task is None:
                        await self._client.cancel(game.id)
                    else:
                        await self._tell(game, "resign")
        except _NETWORK_ERRORS as error:
            log.warning("Couldn't tell Lichess that NOVA is stopping: %r", error)
        await self._client.close()


async def think_about(game: ChessGame, seconds: float) -> tuple[str, int]:
    """Run her chess brain (chess_brain.py) on a game.

    Args:
        game (ChessGame): The game, with her to move.
        seconds (float): The longest she may think.

    Returns:
        tuple[str, int]: The move, like "e2e4", and how good her position is.

    Raises:
        RuntimeError: If it crashed.
        TimeoutError: If it got stuck.
    """
    level = game.level if game.level in LEVELS else "normal"
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "classes.chess_brain", level, f"{seconds:.2f}"),
        *(move.uci() for move in game.board.move_stack),
        cwd=PROJECT_DIR,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, problem = await asyncio.wait_for(process.communicate(), seconds + _BRAIN_START_SECONDS)
    finally:
        if process.returncode is None:
            process.kill()
    if process.returncode != 0:
        raise RuntimeError(problem.decode(errors="replace").strip()[-500:])
    answer = json.loads(output)
    return answer["move"], answer["score"]


def _wait_time(error: Optional[Exception], failures: int) -> float:
    """Decide how long to wait before connecting again.

    Args:
        error (Optional[Exception]): What went wrong, if anything did.
        failures (int): How many times in a row it has failed.

    Returns:
        float: Seconds. Lichess wants a full minute after "too many requests".
    """
    if isinstance(error, LichessError) and error.status == 429:
        return 61.0
    return min(30.0, 2.0 ** (failures - 1))


def _material(board: chess.Board, color: chess.Color) -> str:
    """Say who has more pieces left.

    Args:
        board (chess.Board): The position.
        color (chess.Color): NOVA's color.

    Returns:
        str: A sentence, like "You have an extra knight and 2 extra pawns.".
    """
    ahead: list[str] = []
    behind: list[str] = []
    for piece in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN):
        extra = len(board.pieces(piece, color)) - len(board.pieces(piece, not color))
        if extra:
            name = chess.piece_name(piece)
            (ahead if extra > 0 else behind).append(f"an extra {name}" if abs(extra) == 1 else f"{abs(extra)} extra {name}s")
    if not ahead and not behind:
        return "You both have the same pieces left."
    sides = [f"{who} have {' and '.join(extras)}" for who, extras in (("You", ahead), ("they", behind)) if extras]
    text = ", ".join(sides)
    return f"{text[0].upper()}{text[1:]}."


def _feeling(score: int) -> str:
    """Put a score in words.

    Args:
        score (int): How good her position is, in hundredths of a pawn.

    Returns:
        str: Like "you're winning".
    """
    if abs(score) >= MATE_SOON:
        return "you're about to checkmate them" if score > 0 else "you're about to get checkmated"
    if abs(score) < 80:
        return "it's about even"
    strength = "winning" if abs(score) >= 300 else "a bit better"
    return f"you're {strength}" if score > 0 else f"they're {strength}"
