"""Tests for voice chats: taking turns, and talking with a fake Gemini Live session."""

import asyncio
import math
import struct
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from google.genai import errors, types

pytest.importorskip("discord.ext.voice_recv")

from classes import voice, voice_audio  # noqa: E402  # pylint: disable=wrong-import-position
from classes.agent_tools import CallChannelTools  # noqa: E402  # pylint: disable=wrong-import-position
from classes.config import Config  # noqa: E402  # pylint: disable=wrong-import-position
from classes.sleep import SleepState  # noqa: E402  # pylint: disable=wrong-import-position
from classes.voice_attention import has_words, says_name  # noqa: E402  # pylint: disable=wrong-import-position
from classes.voice_audio import Microphone, VoiceListener  # noqa: E402  # pylint: disable=wrong-import-position
from classes.voice_turns import End, Sound, Speaker, Start, TurnTaker  # noqa: E402  # pylint: disable=wrong-import-position

SAM, ALEX = 1, 2
STEP = 0.02


def tone(level):
    """20 ms of sound; the level makes it recognizable."""
    return struct.pack("<320h", *(int(level * math.sin(i / 3)) for i in range(320)))


def play(script, seconds, nova_talking=lambda now: False):
    """Run people's (start, end, id, level) lines through a TurnTaker; returns [(time, step)]."""
    turns, out = TurnTaker(pause_seconds=0.8), []
    for tick in range(1, int(seconds / STEP)):
        now = tick * STEP
        for start, end, user_id, level in script:
            if start <= now < end:
                turns.hear(user_id, tone(level), now)
        out += [(now, step) for step in turns.step(now, nova_talking(now))]
    return out


def order(steps):
    """Return the steps without sound."""
    return [step for _, step in steps if not isinstance(step, Sound)]


def test_one_person_then_novas_turn():
    steps = play([(1, 2, SAM, 3000)], 4)
    assert order(steps) == [Start(), Speaker(SAM), End([SAM])]
    ended = next(t for t, s in steps if isinstance(s, End))
    assert 2.7 < ended < 2.9


def test_people_talking_over_each_other_are_lined_up_with_nothing_lost():
    steps = play([(1, 3, SAM, 3000), (2, 4, ALEX, 9000)], 7)
    assert order(steps) == [Start(), Speaker(SAM), Speaker(ALEX), End([SAM, ALEX])]
    loud = {SAM: 0, ALEX: 0}
    who = None
    for _, step in steps:
        if isinstance(step, Speaker):
            who = step.user_id
        elif isinstance(step, Sound):
            samples = struct.unpack(f"<{len(step.pcm) // 2}h", step.pcm)
            if any(samples):
                assert (max(samples) > 5000) == (who == ALEX)  # Never mixed together.
                loud[who] += sum(1 for s in samples if s) / 16000
    assert loud[SAM] == pytest.approx(2, abs=0.05) and loud[ALEX] == pytest.approx(2, abs=0.05)


def test_back_and_forth_is_one_turn_with_every_name():
    steps = play([(1, 2, SAM, 3000), (2.5, 3, ALEX, 3000), (3.4, 4, SAM, 3000)], 6)
    assert order(steps)[-1] == End([SAM, ALEX, SAM])


def test_short_noises_are_ignored():
    assert not play([(1, 1.06, SAM, 3000)], 3)
    assert not play([(1, 3, SAM, 30)], 4)  # Too quiet to be talking.


def test_a_short_mhm_does_not_interrupt_nova_but_talking_does():
    assert not play([(1, 1.3, SAM, 3000)], 3, nova_talking=lambda now: True)
    steps = play([(1, 2, SAM, 3000)], 4, nova_talking=lambda now: True)
    assert isinstance(steps[0][1], Start) and 1.4 < steps[0][0] < 1.6
    # The beginning of what they said is still there.
    assert len(steps[2][1].pcm) >= 0.4 * 32000


def test_nobody_waits_forever_and_long_talks_are_split():
    steps = play([(1, 40, SAM, 3000), (2, 3, ALEX, 9000)], 42)
    alex = next(t for t, s in steps if s == Speaker(ALEX))
    assert alex < 14
    ends = [s for _, s in play([(1, 100, SAM, 3000)], 102) if isinstance(s, End)]
    assert len(ends) == 2


def test_leaving_while_waiting():
    turns = TurnTaker()
    for tick in range(20):
        turns.hear(SAM, tone(3000), tick * STEP)
        turns.hear(ALEX, tone(3000), tick * STEP)
        turns.step(tick * STEP)
    turns.forget(SAM)
    turns.forget(ALEX)
    assert [s for t in range(20, 100) for s in turns.step(t * STEP) if isinstance(s, End)]


# ----- A whole call ---------------------------------------------------------


class FakeSession:
    """Stands in for a Live session: remembers what's sent and gives scripted answers."""

    def __init__(self, server):
        self.server, self.queue = server, asyncio.Queue()

    async def send_realtime_input(self, **item):
        self.server.sent.append(item)
        if "activity_end" in item and self.server.answers:
            for message in self.server.answers.pop(0):
                self.queue.put_nowait(message)

    async def send_tool_response(self, function_responses):
        self.server.results += function_responses

    async def receive(self):
        while True:
            message = await self.queue.get()
            if isinstance(message, Exception):
                raise message
            yield message
            if message.server_content and message.server_content.turn_complete:
                return


class FakeGemini:
    """Stands in for the Gemini client."""

    def __init__(self, *answers):
        self.answers, self.sent, self.results, self.configs, self.fail = list(answers), [], [], [], 0
        self.models, self.refused = [], ()
        self.sessions = []
        self.aio = SimpleNamespace(live=SimpleNamespace(connect=self.connect), aclose=self.aclose)

    @asynccontextmanager
    async def connect(self, model, config):
        self.configs.append(config)
        self.models.append(model)
        if model in self.refused:
            raise errors.APIError(1008, {})
        if self.fail:
            self.fail -= 1
            raise ConnectionError("no internet")
        self.sessions.append(FakeSession(self))
        yield self.sessions[-1]

    async def aclose(self):
        pass

    def texts(self):
        """Every note she got, except the time (it changes while the tests run)."""
        return [item["text"] for item in self.sent if "text" in item and not item["text"].startswith("[It's ")]


class FakeVoiceClient:
    """Stands in for Discord's voice connection."""

    def __init__(self, channel):
        self.channel, self.playing, self.connected = channel, None, True

    def listen(self, sink, after):
        self.sink = sink

    def is_listening(self):
        return True

    def is_connected(self):
        return self.connected

    def play(self, source):
        self.playing = source

    def stop_playing(self):
        self.playing = None

    def stop(self):
        pass

    async def disconnect(self, force=False):
        self.connected = False


def person(user_id, name):
    return SimpleNamespace(id=user_id, name=name.lower(), display_name=name, bot=False)


def hears(text):
    """The transcript of what people said."""
    return types.LiveServerMessage(server_content=types.LiveServerContent(input_transcription=types.Transcription(text=text)))


def uses(tool):
    """A call to one of her tools."""
    calls = [types.FunctionCall(id="1", name=tool, args={})]
    return types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=calls))


def says(text, seconds=0.5):
    """A complete spoken answer."""
    sound = types.Blob(data=tone(5000)[:480] * 2 * int(seconds * 50), mime_type="audio/pcm;rate=24000")
    turn = types.Content(role="model", parts=[types.Part(inline_data=sound)])
    return [
        types.LiveServerMessage(
            server_content=types.LiveServerContent(model_turn=turn, output_transcription=types.Transcription(text=text))
        ),
        types.LiveServerMessage(server_content=types.LiveServerContent(generation_complete=True)),
        types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True)),
    ]


def fake_agent(**config):
    quiet = SimpleNamespace(on_message=lambda *a, **k: "ok", on_chat=lambda *a, **k: None, seen=lambda *a: None)
    return SimpleNamespace(
        config=SimpleNamespace(get=lambda: Config(voice_pause_seconds=0.3, **config)),
        sleep=SimpleNamespace(state=SleepState.AWAKE, on_message=quiet.on_message),
        mood=quiet,
        people=quiet,
        remember_user=lambda user: None,
        voice_prompt=lambda channel, members: "be nova",
        voice_tools=lambda channel, text_channel: [],
        away=False,
        come_back=lambda: None,
    )


async def wait_for(check, seconds=4):
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("didn't happen in time")


def run_call(gemini, scenario, agent=None):
    """Run `scenario(call, client)` during a call with Sam and Alex."""

    async def run():
        ended = []
        channel = SimpleNamespace(name="VC", members=[person(SAM, "Sam"), person(ALEX, "Alex")], posts=[])
        channel.guild = SimpleNamespace(me=person(99, "NOVA-AI"))

        async def send(text):
            channel.posts.append(text)

        channel.send = send
        client = FakeVoiceClient(channel)
        call = voice.VoiceCall(agent or fake_agent(), client, SimpleNamespace(id=5), lambda: ended.append(1), gemini)
        call.start()
        await scenario(call, client)
        await call.wait_ended()
        assert ended and not client.connected

    asyncio.run(run())


async def talk(call, member, seconds):
    for _ in range(int(seconds / STEP)):
        call.inbox.put(member, tone(4000))
        await asyncio.sleep(STEP)


def test_greets_then_answers_a_group():
    gemini = FakeGemini(says("yo"), [hears("hey no"), hears("va"), *says("sup sam and alex")])

    async def scenario(call, client):
        sam, alex = client.channel.members
        await wait_for(lambda: client.playing)
        client.playing.cut_off()
        await asyncio.gather(talk(call, sam, 0.5), talk(call, alex, 0.4))
        await wait_for(lambda: client.playing and not client.playing.ended)
        assert len(client.playing.read()) > 3

    run_call(gemini, scenario)
    texts = gemini.texts()
    assert "Sam, Alex" in texts[0]
    assert texts[1:] == ["[From Sam's mic:]", "[From Alex's mic:]", "[Who you heard just now, in order: Sam, Alex]"]
    config = gemini.configs[0]
    assert config.realtime_input_config.automatic_activity_detection.disabled
    assert config.speech_config.voice_config.prebuilt_voice_config.voice_name == "Leda"


def test_is_told_the_time_again_when_it_changes(monkeypatch):
    times = iter(["Friday 9:41 PM", "Friday 9:41 PM", "Friday 9:42 PM"])
    monkeypatch.setattr(voice, "clock", lambda now: next(times))
    gemini = FakeGemini()

    async def scenario(call, client):
        await wait_for(lambda: gemini.sent)
        await call._send_notes()
        await call._send_notes()

    run_call(gemini, scenario)
    told = [item["text"] for item in gemini.sent if item.get("text", "").startswith("[It's ")]
    assert told == ["[It's Friday 9:41 PM.]", "[It's Friday 9:42 PM.]"]


def test_talking_over_nova_stops_her_and_drops_the_rest():
    first, *rest = says("so basically", seconds=3)
    gemini = FakeGemini([first])

    async def scenario(call, client):
        await wait_for(lambda: client.playing)
        speech = client.playing
        await talk(call, client.channel.members[0], 0.7)
        assert speech.ended
        session = gemini.sessions[0]
        session.queue.put_nowait(first)  # Still on its way when she was cut off.
        await asyncio.sleep(0.05)
        assert not call.talking
        interrupted = types.LiveServerContent(interrupted=True)
        session.queue.put_nowait(types.LiveServerMessage(server_content=interrupted))
        await asyncio.sleep(0.05)
        for message in says("ok go on"):
            session.queue.put_nowait(message)
        session.queue.put_nowait(hears("Nova, stop"))
        await wait_for(lambda: call.talking)

    run_call(gemini, scenario)


def test_leave_tool_waits_until_she_said_bye():
    gemini = FakeGemini([uses("leave_call"), *says("bye guys")])

    async def scenario(call, client):
        await wait_for(lambda: client.playing)
        await asyncio.sleep(0.1)
        assert client.connected
        while client.playing.read():
            pass
        await wait_for(lambda: not client.connected)

    run_call(gemini, scenario)
    assert gemini.results[0].name == "leave_call"


def test_says_bye_before_going_away_and_listens_again_when_back():
    gemini = FakeGemini(says("yo"), says("brb 5 min"), says("im back"))
    agent = fake_agent()

    async def scenario(call, client):
        sam = client.channel.members[0]
        await after_greeting(call, client)
        bye = asyncio.create_task(call.say_goodbye("[Say you're going for 5 minutes.]"))
        await wait_for(lambda: client.playing and not call._answering)
        await asyncio.sleep(0.1)
        assert not bye.done()  # Not before people heard all of it.
        while client.playing.read():
            pass
        assert await asyncio.wait_for(bye, 2)
        client.playing, agent.away = None, True
        sent = len(gemini.sent)
        await talk(call, sam, 0.5)
        await asyncio.sleep(0.5)
        assert len(gemini.sent) == sent and client.connected  # Nothing they say goes to Gemini.
        agent.away = False
        await after_greeting(call, client)

    run_call(gemini, scenario, agent)
    assert [text for text in gemini.texts() if "Say you're" in text] == ["[Say you're going for 5 minutes.]", voice._BACK]


def test_says_bye_even_if_people_never_stop_talking(monkeypatch):
    monkeypatch.setattr(voice, "BYE_PATIENCE_SECONDS", 0.5)
    gemini = FakeGemini(says("yo"), [uses("respond"), *says("lol")], says("brb"))

    async def scenario(call, client):
        await after_greeting(call, client)
        talking = asyncio.create_task(talk(call, client.channel.members[0], 6))
        await asyncio.sleep(0.4)
        bye = asyncio.create_task(call.say_goodbye("[bye]"))
        while not bye.done():
            if client.playing is not None:
                client.playing.read()
            await asyncio.sleep(0.005)
        assert bye.result() and not talking.done()
        talking.cancel()

    run_call(gemini, scenario)
    assert "[bye]" in gemini.texts()


def test_reconnects_where_it_left_off(monkeypatch):
    monkeypatch.setattr(voice, "RETRY_DELAYS_SECONDS", (0.05, 0.05))
    update = types.LiveServerSessionResumptionUpdate(resumable=True, new_handle="abc")
    handle = types.LiveServerMessage(session_resumption_update=update)
    gemini = FakeGemini([handle, ConnectionError("dropped")], [hears("nova?"), *says("im back")])

    async def scenario(call, client):
        await wait_for(lambda: gemini.sessions and not gemini.answers[1:])
        await asyncio.sleep(0.15)
        await talk(call, client.channel.members[0], 0.4)
        await wait_for(lambda: client.playing)

    run_call(gemini, scenario)
    assert [c.session_resumption.handle for c in gemini.configs] == [None, "abc"]


def test_uses_the_normal_model_when_the_voice_model_does_not_work(monkeypatch):
    monkeypatch.setattr(voice, "RETRY_DELAYS_SECONDS", (0.05, 0.05, 0.05))
    agent = fake_agent(voice_model="gemini-live-1", gemini_model="gemini-4-live")

    async def scenario(call, client):
        await wait_for(lambda: client.playing)

    refused = FakeGemini(says("yo"))
    refused.refused = ("gemini-live-1",)
    run_call(refused, scenario, agent)  # She still says hi.
    assert refused.models == ["gemini-live-1", "gemini-4-live"]

    async def keep_talking(call, client):
        for _ in range(3):
            await talk(call, client.channel.members[0], 0.5)
        await wait_for(lambda: gemini.sessions)

    gemini = FakeGemini()
    gemini.fail = 2
    run_call(gemini, keep_talking, agent)
    assert gemini.models == ["gemini-live-1", "gemini-live-1", "gemini-4-live"]


def test_gives_up_and_says_so_when_gemini_stays_down(monkeypatch):
    monkeypatch.setattr(voice, "RETRY_DELAYS_SECONDS", (0.02,))
    gemini = FakeGemini()
    gemini.fail = 99

    async def scenario(call, client):
        await talk(call, client.channel.members[0], 0.5)
        await wait_for(lambda: not client.connected)
        assert "hop off" in client.channel.posts[0]

    run_call(gemini, scenario)


def test_quiet_calls_hang_up_on_gemini_until_someone_talks(monkeypatch):
    monkeypatch.setattr(voice, "IDLE_SECONDS", 0.1)
    gemini = FakeGemini([], [hears("nova?"), *says("hey")])

    async def scenario(call, client):
        await wait_for(lambda: gemini.sessions and call._session is None)
        call.on_move(person(3, "Kim [x]"), joined=True)
        await talk(call, client.channel.members[0], 0.4)
        await wait_for(lambda: client.playing)

    run_call(gemini, scenario)
    assert "[Kim (x) (@kim [x]) joined the call.]" in gemini.texts()


def test_breaks_the_ice_once_per_silence():
    gemini = FakeGemini(says("yo"), says("would u rather"), [], [hears("lol")], says("ok new topic"))
    agent = fake_agent(voice_break_ice_minutes=0.4 / 60)

    async def scenario(call, client):
        await after_greeting(call, client)
        call.on_move(person(3, "Kim"), joined=False)
        await after_greeting(call, client)  # Heard without calling respond.
        await asyncio.sleep(1)
        assert client.playing is None and len(gemini.answers) == 3  # Nobody answered, so she leaves it.
        await talk(call, client.channel.members[0], 0.4)
        await asyncio.sleep(1.2)
        assert client.playing is None and len(gemini.answers) == 2  # That was only a noise.
        await talk(call, client.channel.members[0], 0.4)
        await after_greeting(call, client)

    run_call(gemini, scenario, agent)
    asked = [text for text in gemini.texts() if "Break the ice" in text]
    assert len(asked) == 2 and "Sam, Alex" in asked[0]
    assert "[Kim (@kim) left the call.]" in gemini.texts()


@pytest.mark.parametrize("why", ["off", "bedtime", "deafened"])
def test_does_not_break_the_ice_when_she_should_not(why):
    gemini = FakeGemini(says("yo"), says("would u rather"))
    agent = fake_agent(voice_break_ice_minutes=0 if why == "off" else 0.1 / 60)
    if why == "bedtime":
        agent.sleep.state = SleepState.BEDTIME

    async def scenario(call, client):
        if why == "deafened":
            for member in client.channel.members:
                member.voice = SimpleNamespace(self_deaf=True, deaf=False)
        await after_greeting(call, client)
        await asyncio.sleep(0.6)
        assert client.playing is None

    run_call(gemini, scenario, agent)
    assert not any("Break the ice" in text for text in gemini.texts())


def test_says_bye_and_leaves_when_nobody_talks_for_too_long(monkeypatch):
    monkeypatch.setattr(voice, "WORDS_SECONDS", 0.2)
    gemini = FakeGemini(says("yo"), says("would u rather"), says("ok im out"))
    agent = fake_agent(voice_leave_after_quiet_minutes=1.5 / 60, voice_break_ice_minutes=0.4 / 60)

    async def scenario(call, client):
        await after_greeting(call, client)
        await after_greeting(call, client)  # Breaking the ice doesn't count as someone talking.
        await wait_for(lambda: client.playing and not client.playing.ended)
        assert client.connected and voice._TOO_QUIET in gemini.texts()
        client.playing.cut_off()
        await wait_for(lambda: not client.connected)

    run_call(gemini, scenario, agent)
    assert gemini.texts().count(voice._TOO_QUIET) == 1


@pytest.mark.parametrize("why", ["talking", "someone joined", "away", "off", "only noises"])
def test_only_leaves_when_nobody_says_words(monkeypatch, why):
    monkeypatch.setattr(voice, "WORDS_SECONDS", 0.2)
    heard = "<noise>" if why == "only noises" else "so anyway"
    gemini = FakeGemini(says("yo"), *([hears(heard)] for _ in range(4)))
    agent = fake_agent(voice_leave_after_quiet_minutes=0 if why == "off" else 1.5 / 60)

    async def scenario(call, client):
        await after_greeting(call, client)
        agent.away = why == "away"
        for _ in range(4):
            if why in ("talking", "only noises"):
                await talk(call, client.channel.members[0], 0.3)
            elif why == "someone joined":
                call.on_move(client.channel.members[0], joined=True)
            await asyncio.sleep(0.6)
        assert (call._going is not None) == (why == "only noises")

    run_call(gemini, scenario, agent)


def test_leaves_without_a_word_when_nobody_can_hear_her(monkeypatch):
    monkeypatch.setattr(voice, "WORDS_SECONDS", 0.2)
    gemini = FakeGemini(says("yo"))

    async def scenario(call, client):
        await after_greeting(call, client)
        for member in client.channel.members:
            member.voice = SimpleNamespace(self_deaf=True, deaf=False)
        await wait_for(lambda: not client.connected)

    run_call(gemini, scenario, fake_agent(voice_leave_after_quiet_minutes=1 / 60))
    assert voice._TOO_QUIET not in gemini.texts()


def test_leaves_when_alone_or_asleep():
    agent = fake_agent(voice_leave_after_minutes=0.001)

    async def alone(call, client):
        client.channel.members.clear()
        await wait_for(lambda: not client.connected)

    run_call(FakeGemini(), alone, agent)

    async def asleep(call, client):
        agent.sleep.state = SleepState.ASLEEP
        await wait_for(lambda: not client.connected)

    run_call(FakeGemini(), asleep, agent)


def test_never_joins_without_telling_people(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(voice.discord, "VoiceChannel", SimpleNamespace)

    async def refuse(text):
        raise voice.discord.HTTPException(SimpleNamespace(status=403, reason="no"), "no")

    allowed = SimpleNamespace(connect=True, speak=True)
    guild = SimpleNamespace(id=9, me=None)
    channel = SimpleNamespace(id=1, name="VC", guild=guild, permissions_for=lambda me: allowed, send=refuse)
    member = SimpleNamespace(voice=SimpleNamespace(channel=channel))

    async def run():
        chats = voice.VoiceChats(fake_agent())
        with pytest.raises(voice.VoiceError, match="can't tell people"):
            await chats.join(member, SimpleNamespace(send=refuse))
        with pytest.raises(voice.VoiceError, match="get in a voice channel"):
            await chats.join(SimpleNamespace(voice=None), None)

    asyncio.run(run())


# ----- Dropping in by herself -------------------------------------------------


def voice_channel(channel_id, *members, **extra):
    """A voice channel she's allowed in."""
    allowed = SimpleNamespace(view_channel=True, connect=True, speak=True, move_members=False)
    fields = {"user_limit": 0, "permissions_for": lambda me: allowed, "posts": [], **extra}
    channel = SimpleNamespace(id=channel_id, name=f"VC{channel_id}", members=list(members), **fields)

    async def send(text):
        channel.posts.append(text)

    channel.send = send
    return channel


def server(*channels, afk=None):
    guild = SimpleNamespace(id=9, me=person(99, "NOVA"), voice_channels=list(channels), afk_channel=afk)
    for channel in channels:
        channel.guild = guild
    return guild


def dropping_in(monkeypatch, agent=None):
    """VoiceChats where it's time to look, and joining only writes down the channel."""
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    chats, joined = voice.VoiceChats(agent or fake_agent()), []
    chats._last_look -= 21 * 60

    async def connect(channel, text_channel):
        joined.append(channel.id)

    chats._connect = connect
    return chats, joined


def test_drops_in_on_the_fullest_channel_every_20_minutes(monkeypatch):
    chats, joined = dropping_in(monkeypatch)
    music = SimpleNamespace(bot=True)
    bots, one, two = voice_channel(1, music, music, music), voice_channel(2, person(1, "Sam")), voice_channel(3)
    guild = server(bots, one, two)
    asyncio.run(chats.drop_in([guild]))
    assert joined == [2] and "Google" in one.posts[0]  # One person is enough, and they're told.
    two.members += [person(2, "Alex"), person(3, "Kim")]
    asyncio.run(chats.drop_in([guild]))
    assert joined == [2]  # Not time yet.
    chats._last_look -= 20 * 60
    asyncio.run(chats.drop_in([guild]))
    assert joined == [2, 3]


def test_does_not_drop_in_where_or_when_she_should_not(monkeypatch):
    sam, alex = person(1, "Sam"), person(2, "Alex")
    denied = SimpleNamespace(view_channel=True, connect=False, speak=True, move_members=False)
    afk = voice_channel(1, sam)
    full = voice_channel(2, sam, alex, user_limit=2)
    private = voice_channel(3, sam, permissions_for=lambda me: denied)
    empty = voice_channel(4)
    chats, joined = dropping_in(monkeypatch)
    asyncio.run(chats.drop_in([server(afk, full, private, empty, afk=afk)]))
    assert not joined and not any(channel.posts for channel in (afk, full, private, empty))

    guild = server(voice_channel(5, sam))
    sleepy = fake_agent()
    for state in (SleepState.ASLEEP, SleepState.BEDTIME, SleepState.WOKEN):
        sleepy.sleep.state = state
        chats, joined = dropping_in(monkeypatch, sleepy)
        asyncio.run(chats.drop_in([guild]))
        assert not joined
    for setting in ({"voice_drop_in_minutes": 0}, {"voice_enabled": False}):
        chats, joined = dropping_in(monkeypatch, fake_agent(**setting))
        asyncio.run(chats.drop_in([guild]))
        assert not joined
    chats, joined = dropping_in(monkeypatch)
    chats.calls[9] = object()  # Already in a call there.
    asyncio.run(chats.drop_in([guild]))
    assert not joined


def test_never_posts_in_or_drops_in_on_listed_voice_channels(monkeypatch):
    monkeypatch.setattr(voice.discord, "VoiceChannel", SimpleNamespace)
    chats, joined = dropping_in(monkeypatch, fake_agent(never_message_in=("vc1", "rules")))
    listed, other = voice_channel(1, person(1, "Sam"), person(2, "Alex")), voice_channel(2, person(3, "Kim"))
    guild = server(listed, other)
    asyncio.run(chats.drop_in([guild]))
    assert joined == [2] and not listed.posts  # The fullest one is listed, so she picks the other.

    asker = SimpleNamespace(voice=SimpleNamespace(channel=listed))
    rules, general = voice_channel(3), voice_channel(4)
    rules.name, general.name = "rules", "general"
    with pytest.raises(voice.VoiceError, match="can't tell people"):
        asyncio.run(chats.join(asker, rules))
    assert joined == [2]
    asyncio.run(chats.join(asker, general))  # The notice goes where she was asked.
    assert joined == [2, 1] and "Google" in general.posts[0]
    assert not listed.posts and not rules.posts


@pytest.mark.parametrize("how", ["!leave", "disconnected", "asked out loud", "too quiet", "by herself"])
def test_stays_out_after_being_sent_away_until_everyone_left(monkeypatch, how):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    real_call = voice.VoiceCall
    monkeypatch.setattr(voice, "VoiceCall", lambda *a, **k: real_call(*a, **k, gemini=FakeGemini()))
    sam = person(1, "Sam")
    channel = voice_channel(5, sam)
    guild = server(channel)
    sam.guild = guild.me.guild = guild
    here, nowhere = SimpleNamespace(channel=channel), SimpleNamespace(channel=None)

    async def connect(**kwargs):
        return FakeVoiceClient(channel)

    channel.connect = connect

    async def look(chats):
        chats._last_look -= 21 * 60
        await chats.drop_in([guild])
        return 9 in chats.calls

    async def run():
        chats = voice.VoiceChats(fake_agent())
        assert await look(chats)
        call = chats.calls[9]
        if how == "!leave":
            assert await chats.leave(guild)
        elif how == "disconnected":
            chats.on_voice_state(guild.me, here, nowhere)
        elif how == "asked out loud":
            call.leave_call()
        elif how == "too quiet":
            channel.members[0].voice = SimpleNamespace(self_deaf=True, deaf=False)  # So there's no bye to wait for.
            call._words_at -= 12 * 60
        else:
            call.end()
            chats.on_voice_state(guild.me, here, nowhere)  # Discord reports that too.
        await wait_for(lambda: not chats.calls)
        assert await look(chats) == (how == "by herself")
        channel.members.clear()
        chats.on_voice_state(sam, here, nowhere)
        channel.members.append(sam)
        chats.on_voice_state(sam, nowhere, here)
        assert 9 in chats.calls or await look(chats)
        await chats.close()

    asyncio.run(run())


# ----- Is it for her? ---------------------------------------------------------


@pytest.mark.parametrize("text", ["Hey Nova!", "no va, you there", "novah what", "노바야 안녕", "NOVA-AI help"])
def test_hears_her_name(text):
    assert says_name(text, ["nova", "NOVA-AI"], ["Noma", "Sam"])


@pytest.mark.parametrize("text", ["Noma, come here", "a novel idea", "no way", "over there", "supernova", ""])
def test_similar_words_are_not_her_name(text):
    assert not says_name(text, ["nova", "NOVA-AI"], ["Noma", "Sam"])


async def after_greeting(call, client):
    """Let her finish saying hi."""
    await wait_for(lambda: client.playing and not call._answering)
    while client.playing.read():
        pass
    client.playing = None


async def quiet_after(call, client, member):
    """Someone talks, and she says nothing."""
    before = len(call._gemini.answers)
    await talk(call, member, 0.4)
    await wait_for(lambda: len(call._gemini.answers) < before)
    await asyncio.sleep(0.2)
    assert client.playing is None and not call.talking


def test_she_is_only_heard_when_she_calls_respond():
    gemini = FakeGemini(
        says("yo"),
        [hears("alex pass the ammo"), *says("i got ammo")],
        [hears("what do you think"), uses("respond"), *says("go left")],
        [hears("ok alex go left"), *says("told you")],
    )

    async def scenario(call, client):
        sam, alex = client.channel.members
        await after_greeting(call, client)
        call._spoke_at, call._joined_in_at = float("-inf"), voice.time.monotonic()  # Not talking with her.
        await quiet_after(call, client, sam)
        await talk(call, alex, 0.4)
        await after_greeting(call, client)
        await quiet_after(call, client, sam)  # Each turn is a new choice.

    run_call(gemini, scenario)
    assert [result.name for result in gemini.results] == ["respond"]
    assert gemini.texts().count(voice._UNHEARD) == 1


def test_what_she_said_just_before_calling_respond_is_heard_too():
    gemini = FakeGemini(says("yo"), [hears("you there"), *says("yeah")[:2], uses("respond")])

    async def scenario(call, client):
        await after_greeting(call, client)
        await talk(call, client.channel.members[0], 0.4)
        await after_greeting(call, client)

    run_call(gemini, scenario)


def test_respond_is_refused_while_someone_is_talking():
    async def scenario(call, client):
        await after_greeting(call, client)
        await talk(call, client.channel.members[0], 0.4)
        assert "Listen first" in call.respond() and "Listen first" in call.leave_call()
        assert not call._speaking_up and call._leave_at is None

    run_call(FakeGemini(says("yo")), scenario)


def test_is_heard_without_respond_when_alone_with_someone_or_turned_off():
    async def scenario(call, client):
        await after_greeting(call, client)
        await talk(call, client.channel.members[0], 0.4)
        await wait_for(lambda: client.playing)

    async def alone(call, client):
        client.channel.members.pop()
        await scenario(call, client)

    run_call(FakeGemini(says("yo"), [hears("what now"), *says("idk")]), alone)
    agent = fake_agent(voice_decides_when_to_speak=False)
    run_call(FakeGemini(says("yo"), [hears("what now"), *says("idk")]), scenario, agent)


# ----- Noises that aren't talking ---------------------------------------------


@pytest.mark.parametrize("text, words", [("", False), ("<noise>", False), ("<noise> hi", True), ("노바", True)])
def test_noises_are_not_words(text, words):
    assert has_words(text) == words


def test_reacts_to_a_noise_but_not_to_the_next_one_right_away():
    noise = [uses("react_to_noise"), *says("was that ur dog")]
    gemini = FakeGemini(says("yo"), noise, noise, noise)
    agent = fake_agent(voice_noise_wait_seconds=30)

    async def scenario(call, client):
        sam = client.channel.members[0]
        await after_greeting(call, client)
        await talk(call, sam, 0.3)
        await after_greeting(call, client)
        await quiet_after(call, client, sam)
        call._noise_at -= 30
        await talk(call, sam, 0.3)
        await after_greeting(call, client)

    run_call(gemini, scenario, agent)
    outputs = [result.response["output"] for result in gemini.results]
    assert ["let this one go" in output for output in outputs] == [False, True, False]


def test_a_noise_is_not_taken_for_talking_to_her_when_alone_with_someone():
    gemini = FakeGemini(says("yo"), says("huh"), [hears("<noise>"), *says("what")], [*says("idk"), hears("what now")])

    async def scenario(call, client):
        sam = client.channel.members[0]
        client.channel.members.pop()
        await after_greeting(call, client)
        await quiet_after(call, client, sam)
        await quiet_after(call, client, sam)
        await talk(call, sam, 0.4)
        await after_greeting(call, client)  # The words came in after her answer.

    run_call(gemini, scenario)


def test_reacting_to_noises_can_be_turned_off():
    for on in (True, False):
        gemini = FakeGemini(says("yo"))
        run_call(gemini, after_greeting, fake_agent(voice_react_to_noise=on))
        names = [tool.name for tool in gemini.configs[0].tools[0].function_declarations]
        assert ("react_to_noise" in names) == on


# ----- Reading text channels during a call -----------------------------------


def text_channel(name, readers, messages=()):
    async def history(limit):
        for message in list(messages)[:limit]:  # Newest first, like Discord.
            yield message

    def permissions_for(member):
        return SimpleNamespace(view_channel=member.id in readers, read_message_history=member.id in readers)

    return SimpleNamespace(name=name, history=history, permissions_for=permissions_for, members=[])


def posted(author, text, minutes, guild, **extra):
    when = voice.discord.utils.utcnow() - timedelta(minutes=minutes)
    fields = {"attachments": [], "embeds": [], "stickers": [], **extra}
    return SimpleNamespace(author=author, clean_content=text, created_at=when, guild=guild, **fields)


def call_channel():
    """A call with Sam and Alex, in a server where only Sam can see #staff."""
    nova, sam, alex = person(99, "NOVA"), person(SAM, "Sam"), person(ALEX, "Alex")
    guild = SimpleNamespace(me=nova, voice_channels=[], stage_channels=[])
    picture = SimpleNamespace(content_type="image/png", filename="cat.png")
    messages = [posted(nova, "lol", 1, guild), posted(sam, "look\nat this", 130, guild, attachments=[picture])]
    everyone = {99, SAM, ALEX}
    guild.text_channels = [
        text_channel("🎮-general", everyone, messages),
        text_channel("staff", {99, SAM}, [posted(sam, "secret", 1, guild)]),
        text_channel("memes", everyone),
        text_channel("meme-requests", everyone),
    ]
    vc = text_channel("Gaming VC", everyone)
    vc.guild, vc.members = guild, [sam, alex, nova]
    nova.bot = True
    return vc


def test_reads_a_channel_by_its_spoken_name():
    tools = CallChannelTools(call_channel())
    text = asyncio.run(tools.read_channel("General"))
    assert text.splitlines()[1:] == ["Sam (2 h ago): look at this [picture]", "You (1 min ago): lol"]
    assert asyncio.run(tools.read_channel("memes")) == "#memes is empty."
    assert "meme-requests" in asyncio.run(tools.read_channel("meme"))  # Asks which one.
    assert asyncio.run(tools.read_channel("genral")).startswith("Newest messages in #🎮-general")


def test_channels_somebody_in_the_call_cannot_see_stay_secret():
    vc = call_channel()
    tools = CallChannelTools(vc)
    for answer in (asyncio.run(tools.read_channel("staff")), tools.check_channel("staff")):
        assert "no channel like 'staff'" in answer and "secret" not in answer
        assert "staff" not in answer.split("look at:")[1]
    vc.members.pop(1)  # Once Alex leaves, Sam may hear it.
    assert "secret" in asyncio.run(tools.read_channel("staff"))
    vc.members.clear()
    assert "look at: none" in asyncio.run(tools.read_channel("staff"))


def test_her_microphone_is_less_clear_but_as_loud():
    def after(amount, pitch):
        """How loud a tone is after the microphone, compared to before."""
        pcm = struct.pack("<9600h", *(int(6000 * math.sin(2 * math.pi * pitch * i / 24000)) for i in range(9600)))
        microphone = Microphone(amount)
        heard = b"".join(microphone.record(pcm[start : start + 960]) for start in range(0, len(pcm), 960))
        assert len(heard) == len(pcm)
        return voice_audio.loudness(heard[4800:]) / voice_audio.loudness(pcm[4800:])

    assert after(0, 1000) == 1
    assert 0.6 < after(0.5, 1000) < 1.5
    assert after(0.5, 50) < 0.3 and after(0.5, 11000) < 0.3  # Rumble and crisp sounds are gone.
    loud = struct.pack("<480h", *([32767, -32768] * 240))
    assert len(Microphone(5).record(loud)) == len(loud)  # Never breaks on the loudest sound.


def test_filler_in_sound_packets_is_removed():
    heard = []
    listener = VoiceListener(lambda member, pcm: heard.append(pcm))
    listener._decrypt = lambda user_id, packet: packet
    sound = b"\xf8\xff\xfe"
    for data, padding in ((sound, False), (sound + b"\0\0\3", True), (b"\0\0\0\4", True)):
        listener.write(person(SAM, "Sam"), SimpleNamespace(opus=data, packet=SimpleNamespace(padding=padding)))
    assert len(heard) == 2 and heard[0] == heard[1]


# ----- Answering people, without jumping in all the time -----------------------


def test_is_asked_again_when_someone_says_her_name_and_she_says_nothing():
    silent = says("x")[2:]  # Gemini finishes its turn without a word.
    about_her = [hears("nova is so funny"), *silent]
    gemini = FakeGemini(says("yo"), [hears("nova you there"), *silent], [uses("respond"), *says("yeah")], about_her, silent)

    async def scenario(call, client):
        sam = client.channel.members[0]
        await after_greeting(call, client)
        await talk(call, sam, 0.4)
        await after_greeting(call, client)
        await talk(call, sam, 0.4)
        await wait_for(lambda: gemini.texts().count(voice._NUDGE) == 2)
        await asyncio.sleep(1.5)
        assert client.playing is None  # She may still decide it wasn't for her, and is only asked once.

    run_call(gemini, scenario)
    assert gemini.texts().count(voice._NUDGE) == 2


def test_a_small_noise_does_not_make_her_drop_an_answer():
    gemini = FakeGemini(says("yo"), [hears("nova what do you think")])

    async def scenario(call, client):
        sam, alex = client.channel.members
        await after_greeting(call, client)
        await talk(call, sam, 0.4)
        await wait_for(lambda: call._awaiting and call._owed)
        sent = len(gemini.sent)
        await talk(call, alex, 0.25)
        await asyncio.sleep(0.5)
        assert len(gemini.sent) == sent
        for message in [uses("respond"), *says("go left")]:
            gemini.sessions[0].queue.put_nowait(message)
        await after_greeting(call, client)

    run_call(gemini, scenario)


def test_joins_in_only_now_and_then_but_can_always_answer():
    async def scenario(call, client):
        await after_greeting(call, client)
        call._spoke_at = float("-inf")  # Nobody is talking with her.
        assert "hear you now" in call.respond(joining_in=True)
        call._hold_back()
        assert "let them talk" in call.respond(joining_in=True) and not call._speaking_up
        assert "hear you now" in call.respond()
        call._hold_back()
        call._owed = True
        assert "hear you now" in call.respond(joining_in=True)

    run_call(FakeGemini(says("yo")), scenario)


def test_a_forgotten_answer_is_heard_when_chatting_with_her_but_not_every_time():
    forgot = [hears("that boss was rough"), *says("rip")]
    thinking = [hears("yeah"), *says("They're not talking to me, so I'll stay quiet.")]
    gemini = FakeGemini(says("yo"), forgot, forgot, forgot, forgot, thinking)

    async def scenario(call, client):
        sam, alex = client.channel.members
        await after_greeting(call, client)
        for _ in range(2):  # Whoever answers her "yo", and then the same person again.
            await talk(call, sam, 0.4)
            await after_greeting(call, client)
        assert call._joined_in_at is None
        await talk(call, alex, 0.4)
        await after_greeting(call, client)  # Someone else, so that was joining in.
        assert call._joined_in_at is not None
        await quiet_after(call, client, sam)  # Not again right away.
        call._joined_in_at = None
        await quiet_after(call, client, sam)  # Her thoughts are never said out loud.

    run_call(gemini, scenario)


def test_a_forgotten_answer_is_heard_before_it_is_finished_when_chatting_with_her():
    start = says("yeah that was so rough")[0]
    gemini = FakeGemini(says("yo"), [hears("that boss was rough"), start], [hears("pass the ammo"), start])

    async def scenario(call, client):
        sam, alex = client.channel.members
        await after_greeting(call, client)
        await talk(call, sam, 0.4)
        await wait_for(lambda: client.playing and call._answering)  # The rest is still coming.
        client.playing.cut_off()
        client.playing, call._answering, call._awaiting = None, False, False
        await quiet_after(call, client, alex)  # Not for her, so she thinks it through first.

    run_call(gemini, scenario)


def test_answers_sooner_when_someone_is_talking_to_her():
    async def scenario(call, client):
        await after_greeting(call, client)
        assert call._is_for_her()  # Anyone may be answering her "yo".
        call._spoke_at = float("-inf")
        assert not call._is_for_her()
        await asyncio.sleep(0.1)
        assert call.turns.pause_seconds == pytest.approx(0.3)
        call._owed = True
        assert call._is_for_her()
        call._owed = False
        client.channel.members.pop()
        await asyncio.sleep(0.1)
        assert call.turns.pause_seconds == pytest.approx(0.3 * voice.QUICK_PAUSE)

    run_call(FakeGemini(says("yo")), scenario)


def test_what_people_say_while_connecting_fails_is_not_lost(monkeypatch):
    monkeypatch.setattr(voice, "IDLE_SECONDS", 0.1)
    monkeypatch.setattr(voice, "RETRY_DELAYS_SECONDS", (0.3, 0.3))
    gemini = FakeGemini(says("yo"), [hears("nova?"), *says("hey")])

    async def scenario(call, client):
        await after_greeting(call, client)
        await wait_for(lambda: call._session is None)
        gemini.fail = 1
        before = len(gemini.sent)
        await talk(call, client.channel.members[0], 0.2)
        await after_greeting(call, client)
        sound = sum(len(item["audio"].data) for item in gemini.sent[before:] if "audio" in item)
        assert sound >= 0.2 * 32000

    run_call(gemini, scenario)


def test_starts_over_right_away_when_the_old_conversation_is_gone():
    async def scenario(call, client):
        await after_greeting(call, client)
        call._resume_handle = "old"
        await call._connection_failed(ConnectionError("1008 BidiGenerateContent session not found or expired"))
        assert call._resume_handle is None and call._retry_at <= voice.time.monotonic() and not call._failures

    run_call(FakeGemini(says("yo")), scenario)


def test_joins_the_fullest_channel_when_asked_by_someone_who_is_not_in_one(monkeypatch):
    chats, joined = dropping_in(monkeypatch)
    one, two = voice_channel(1, person(1, "Sam")), voice_channel(2, person(2, "Alex"), person(3, "Kim"))
    text = voice_channel(3)
    server(one, two)
    text.guild = one.guild
    chats._stay_out.add(2)  # She was sent away, but now someone wants her back.
    assert asyncio.run(chats.join_for(SimpleNamespace(voice=None), text)) == "VC2" and joined == [2]
    one.members.clear()
    two.members.clear()
    with pytest.raises(voice.VoiceError, match="nobody is in a voice channel"):
        asyncio.run(chats.join_for(SimpleNamespace(voice=None), text))
