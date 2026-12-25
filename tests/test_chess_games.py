"""Tests for NOVA's chess games, against a stand-in for Lichess."""

import asyncio
import json
import random
from types import SimpleNamespace

import chess
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import setup_lichess
from classes import chess_games
from classes.chess_games import ChessError, ChessGames, think_about
from classes.config import Config
from classes.lichess import LichessClient
from classes.mood import StatusRotation
from classes.sleep import SleepState


class FakeLichess:
    """Just enough of Lichess for one game at a time. The person's moves are given in advance."""

    def __init__(self, person_moves=(), title="BOT", games=0):
        self.person_moves, self.title, self.count = list(person_moves), title, games
        self.moves, self.log, self.status, self.winner = [], [], "started", None
        self.nova_color, self.extra = None, {}
        self.joined, self.changed = asyncio.Event(), asyncio.Event()
        self.drop_stream_after = None  # Break the connection once, after this many moves.
        app = web.Application()
        app.add_routes(
            [
                web.get("/api/account", self.account),
                web.post("/api/token/test", self.token),
                web.get("/api/stream/event", self.events),
                web.get("/api/bot/game/stream/{id}", self.game),
                web.post("/{path:.*}", self.post),
            ]
        )
        self.server = TestServer(app)

    async def account(self, request):
        return web.json_response({"id": "nova", "username": "Nova", "title": self.title, "count": {"all": self.count}})

    async def token(self, request):
        token = await request.text()
        return web.json_response({token: {"scopes": "bot:play,challenge:write"} if token == "good" else None})

    async def post(self, request):
        path = request.path.removeprefix("/api/")
        assert request.headers["Authorization"] == "Bearer good"
        self.log.append(path)
        if path == "challenge/open":
            self.settings = dict(await request.post())
            return web.json_response({"id": "abc", "url": "https://lichess.org/game/abc"})
        if path.endswith("/accept"):
            self.nova_color = request.query["color"]
        elif "/move/" in path:
            board = self.board()
            if chess.COLOR_NAMES[board.turn] != self.nova_color:
                return web.json_response({"error": "Not your turn, or game already over"}, status=400)
            self.play(path.rsplit("/", 1)[1])
        elif path.endswith("resign"):
            self.end("resign", None)
        elif path.endswith("claim-victory"):
            self.end("timeout", self.nova_color)
        self.changed.set()
        return web.json_response({"ok": True})

    def board(self):
        board = chess.Board()
        for move in self.moves:
            board.push_uci(move)
        return board

    def play(self, move):
        assert chess.Move.from_uci(move) in self.board().legal_moves
        self.moves.append(move)
        board = self.board()
        if board.is_checkmate():
            self.end("mate", chess.COLOR_NAMES[not board.turn])

    def end(self, status, winner):
        self.status, self.winner = status, winner

    def state(self):
        state = {"type": "gameState", "moves": " ".join(self.moves), "wtime": 30000, "btime": 30000, "status": self.status}
        state.update(self.extra)
        return {**state, "winner": self.winner} if self.winner else state

    async def lines(self, request):
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b"\n")
        return response

    async def events(self, request):
        response = await self.lines(request)
        await self.joined.wait()
        await response.write(json.dumps({"type": "gameStart", "game": {"gameId": "abc"}}).encode() + b"\n")
        return response

    async def game(self, request):
        response = await self.lines(request)
        sides = {side: {"id": "nova" if side == self.nova_color else "sam", "name": side} for side in ("white", "black")}
        full = {"type": "gameFull", **sides, "state": self.state()}
        await response.write(json.dumps(full).encode() + b"\n")
        while self.status == "started":
            person_to_move = chess.COLOR_NAMES[self.board().turn] != self.nova_color
            if person_to_move and self.person_moves:
                self.play(self.person_moves.pop(0))
            else:
                await self.changed.wait()
                self.changed.clear()
            if self.drop_stream_after is not None and len(self.moves) >= self.drop_stream_after:
                self.drop_stream_after = None
                return response
            # Twice, because Lichess also sends updates without a new move.
            await response.write((json.dumps(self.state()) + "\n").encode() * 2)
        return response


def make_agent(state=SleepState.AWAKE, **config):
    said = []

    async def resolve_channel(channel_id, user_id):
        return (channel_id, user_id)

    async def speak_up(channel, situation):
        said.append((channel, situation))

    return SimpleNamespace(
        config=SimpleNamespace(get=lambda: Config(**config)),
        sleep=SimpleNamespace(state=state),
        rng=random.Random(1),
        status=StatusRotation(random.Random(1)),
        update_presence=lambda: None,
        resolve_channel=resolve_channel,
        speak_up=speak_up,
        said=said,
    )


def play(test, lichess=None, agent=None, answers=(), **options):
    """Run a test with a stand-in Lichess; NOVA plays `answers` in order."""
    answers = list(answers)

    async def think(game, seconds):
        await asyncio.sleep(0)
        return answers.pop(0), 50

    async def run():
        fake = lichess() if lichess else FakeLichess()
        async with fake.server:
            games = ChessGames(agent or make_agent(), LichessClient("good", str(fake.server.make_url("")).rstrip("/")), think)
            try:
                await asyncio.wait_for(test(games, fake), 20)
            finally:
                await games.close()

    asyncio.run(run())


def invite(games, user_id=1, channel_id=5, **options):
    options = {"level": "normal", "minutes": 10, "color": "white", **options}
    return games.invite(user_id, "sam", channel_id, **options)


async def until(check):
    while not check():
        await asyncio.sleep(0.01)


FOOLS_MATE = {"lichess": lambda: FakeLichess(["f2f3", "g2g4"]), "answers": ["e7e5", "d8h4"]}


def test_a_whole_game():
    agent = make_agent()

    async def test(games, lichess):
        game = await invite(games)
        assert game.url == "https://lichess.org/game/abc"
        assert lichess.nova_color == "black"  # Sam wanted white.
        assert lichess.settings["clock.limit"] == "600" and lichess.settings["rated"] == "false"
        assert games.prompt_lines(None) == []  # Not playing yet.
        assert await invite(games) is game  # Asking again gives the same link.
        lichess.joined.set()
        await until(lambda: agent.said)
        assert lichess.moves == ["f2f3", "e7e5", "g2g4", "d8h4"]
        assert not games.games
        assert agent.status.text == "playing chess"

    play(test, agent=agent, **FOOLS_MATE)
    ((channel, situation),) = agent.said
    assert channel == (5, None)
    assert "@sam" in situation and "You won by checkmate, after 2 moves" in situation


def test_any_color():
    async def test(games, lichess):
        await invite(games, color="random")
        assert lichess.nova_color in ("white", "black")

    play(test)


def test_a_lost_connection_doesnt_end_the_game(monkeypatch):
    monkeypatch.setattr(chess_games, "_wait_time", lambda error, failures: 0)

    def flaky():
        lichess = FakeLichess(["f2f3", "g2g4"])
        lichess.drop_stream_after = 2
        return lichess

    async def test(games, lichess):
        await invite(games)
        lichess.joined.set()
        await until(lambda: not games.games)
        assert lichess.moves[-1] == "d8h4"

    play(test, flaky, answers=["e7e5", "d8h4"])


def test_offers_and_a_player_who_left():
    async def test(games, lichess):
        game = await invite(games)
        lichess.joined.set()
        await until(lambda: len(lichess.moves) == 2)
        lichess.extra = {"wtakeback": True, "wdraw": True}
        lichess.changed.set()
        await until(lambda: "bot/game/abc/draw/no" in lichess.log)
        assert "bot/game/abc/takeback/yes" in lichess.log
        lichess.extra = {}
        await games._handle(game, {"type": "opponentGone", "gone": True, "claimWinInSeconds": 60})
        await games._handle(game, {})
        assert "bot/game/abc/claim-victory" not in lichess.log
        await games._handle(game, {"type": "opponentGone", "gone": True, "claimWinInSeconds": 0})
        await games._handle(game, {})
        assert "bot/game/abc/claim-victory" in lichess.log

    play(test, lambda: FakeLichess(["e2e4"]), answers=["e7e5"])


def test_she_can_talk_about_a_game():
    async def test(games, lichess):
        await invite(games, channel_id=None)
        lichess.joined.set()
        await until(lambda: len(lichess.moves) == 2 and games.prompt_lines("sam"))
        await until(lambda: "e5" in games.prompt_lines("sam")[0])
        line = games.prompt_lines("sam")[0]
        assert "@sam" in line and "white e4, black e5" in line and "their turn" in line
        # It was started in a DM, so it stays there.
        assert games.prompt_lines(None) == games.prompt_lines("alex") == []

    play(test, lambda: FakeLichess(["e2e4"]), answers=["e7e5"])


def test_she_tells_people_how_to_play_her(monkeypatch):
    monkeypatch.setenv("LICHESS_TOKEN", "good")
    (line,), off = (ChessGames(make_agent(chess_enabled=enabled)).prompt_lines(None) for enabled in (True, False))
    assert "/chess_with_nova" in line and off == []


def test_unused_links_are_taken_back(monkeypatch):
    async def test(games, lichess):
        await invite(games)
        monkeypatch.setattr(chess_games, "JOIN_MINUTES", -1)
        await invite(games)
        await until(lambda: "challenge/abc/cancel" in lichess.log)

    play(test)


def test_stopping_her_resigns():
    async def test(games, lichess):
        await invite(games)
        lichess.joined.set()
        await until(lambda: len(lichess.moves) == 2)
        await games.close()
        assert lichess.log[-1] == "bot/game/abc/resign"

    play(test, lambda: FakeLichess(["e2e4"]), answers=["e7e5"])


@pytest.mark.parametrize(
    "agent, lichess, reason",
    [
        (lambda: make_agent(chess_enabled=False), FakeLichess, "turned off"),
        (lambda: make_agent(SleepState.ASLEEP), FakeLichess, "asleep"),
        (lambda: make_agent(chess_max_games=0), FakeLichess, "already in"),
        (make_agent, lambda: FakeLichess(title=None), "setup_lichess.py"),
    ],
)
def test_when_she_cant_play(agent, lichess, reason):
    async def test(games, fake):
        with pytest.raises(ChessError, match=reason):
            await invite(games)
        assert not games.games and "challenge/open" not in fake.log

    play(test, lichess, agent())


def test_without_a_token(monkeypatch):
    monkeypatch.delenv("LICHESS_TOKEN", raising=False)
    with pytest.raises(ChessError, match="LICHESS_TOKEN"):
        asyncio.run(invite(ChessGames(make_agent())))


def test_her_chess_brain_runs_as_its_own_program():
    game = chess_games.ChessGame("abc", "", 1, "sam", 5, chess.BLACK, "easy")
    for move in ("f2f3", "e7e5", "g2g4"):
        game.board.push_uci(move)
    move, score = asyncio.run(think_about(game, 1))
    assert move == "d8h4" and score > 1000


@pytest.mark.parametrize(
    "token, options, typed, result, upgraded",
    [
        ("good", {"title": None}, "nova", "now a Bot account", True),
        ("good", {"title": None}, "", "Nothing was changed", False),
        ("good", {"title": None, "games": 3}, "nova", "already played", False),
        ("good", {}, "nova", "All set", False),
        ("bad", {"title": None}, "nova", "doesn't work", False),
    ],
)
def test_the_setup(monkeypatch, token, options, typed, result, upgraded):
    monkeypatch.setattr("builtins.input", lambda prompt: typed)

    async def run():
        lichess = FakeLichess(**options)
        async with lichess.server:
            client = LichessClient("good", str(lichess.server.make_url("")).rstrip("/"))
            assert result in await setup_lichess.set_up(client, token)
            await client.close()
        assert ("bot/account/upgrade" in lichess.log) == upgraded

    asyncio.run(run())
