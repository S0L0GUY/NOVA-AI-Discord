"""Voice chat sound: hearing each person separately, and playing what NOVA says.

Discord sends every person's voice as its own stream, so NOVA always knows who
is talking. Voice chats are end-to-end encrypted. discord.py joins the
encrypted call, and VoiceListener unlocks what it receives.
"""

import audioop
import logging
import threading
from collections import deque
from typing import Any, Callable, Optional

import davey
import discord
from discord import opus
from discord.ext import voice_recv

log = logging.getLogger(__name__)

HEARD_RATE = 16000  # What Gemini Live listens to: 16-bit mono at 16 kHz.
SPOKEN_RATE = 24000  # What Gemini Live answers with: 16-bit mono at 24 kHz.

# Stop playing if Gemini sends nothing for this many 20 ms frames mid-sentence.
_MAX_WAITING_FRAMES = 250


class _HeardDecoder(opus.Decoder):
    """Turns Discord's sound packets straight into what Gemini listens to."""

    SAMPLING_RATE = HEARD_RATE
    CHANNELS = 1
    SAMPLE_SIZE = 2
    SAMPLES_PER_FRAME = HEARD_RATE // 50
    FRAME_SIZE = SAMPLES_PER_FRAME * SAMPLE_SIZE


class _SpokenEncoder(opus.Encoder):
    """Turns Gemini's voice straight into Discord's sound packets."""

    SAMPLING_RATE = SPOKEN_RATE
    CHANNELS = 1
    SAMPLE_SIZE = 2
    SAMPLES_PER_FRAME = SPOKEN_RATE // 50
    FRAME_SIZE = SAMPLES_PER_FRAME * SAMPLE_SIZE


def loudness(pcm: bytes) -> int:
    """Measure how loud a piece of 16-bit sound is.

    Args:
        pcm (bytes): The sound.

    Returns:
        int: From 0 (silent) to 32767.
    """
    return audioop.rms(pcm, 2)


class VoiceListener(voice_recv.AudioSink):
    """Receives everyone's voice from Discord, one person at a time."""

    def __init__(self, on_sound: Callable[[Any, bytes], None]):
        """Set up the listener.

        Args:
            on_sound (Callable[[Any, bytes], None]): Called with (member, 16 kHz mono sound)
                about every 20 ms per person talking. Runs on another thread.
        """
        super().__init__()
        self.on_sound = on_sound
        self._decoders: dict[int, _HeardDecoder] = {}
        self._failed: set[int] = set()  # People whose voice couldn't be read, to log it once.

    def wants_opus(self) -> bool:
        """Ask for the packets as Discord sent them, because they're still encrypted.

        Returns:
            bool: Always True.
        """
        return True

    def write(self, user: Any, data: voice_recv.VoiceData) -> None:
        """Unlock and decode one packet. An unreadable one is skipped, so it can't stop the call.

        Args:
            user (Any): Who's talking, or None if Discord hasn't said yet.
            data (voice_recv.VoiceData): The packet.
        """
        if user is None or user.bot:
            return
        packet = data.opus or b""
        if packet and getattr(data.packet, "padding", False):
            # Discord apps sometimes add filler to a packet, or send only filler. Its last byte is its length.
            packet = packet[: -packet[-1]] if 0 < packet[-1] < len(packet) else b""
            if not packet:
                return
        try:
            packet = self._decrypt(user.id, packet)
            decoder = self._decoders.get(user.id)
            if decoder is None:
                decoder = self._decoders[user.id] = _HeardDecoder()
            # An empty packet is one that got lost; the decoder fills the gap.
            pcm = decoder.decode(packet or None, fec=False)
        except (ValueError, RuntimeError, discord.opus.OpusError) as error:
            if user.id not in self._failed:
                self._failed.add(user.id)
                # Normal for a moment while someone joins and the keys change.
                log.info("Couldn't read some of @%s's voice (%d bytes, %r).", user.name, len(packet), error)
            return
        self._failed.discard(user.id)
        self.on_sound(user, pcm)

    def _decrypt(self, user_id: int, packet: bytes) -> bytes:
        """Remove the end-to-end encryption from a packet.

        Args:
            user_id (int): Who sent it.
            packet (bytes): The packet.

        Returns:
            bytes: The sound packet, or b"" for a lost one.

        Raises:
            ValueError: If it can't be decrypted.
        """
        connection = self.voice_client._connection  # type: ignore[union-attr]
        if not packet or not connection.dave_protocol_version or connection.dave_session is None:
            return packet
        return connection.dave_session.decrypt(user_id, davey.MediaType.audio, packet)

    def cleanup(self) -> None:
        """Forget everyone's decoder when the call ends."""
        self._decoders.clear()


class Speech(discord.AudioSource):
    """Something NOVA is saying, played while Gemini is still sending the rest of it."""

    def __init__(self) -> None:
        """Start with nothing to say yet."""
        self._pcm = bytearray()
        self._lock = threading.Lock()
        self._encoder = _SpokenEncoder(application="voip", bitrate=64, signal_type="voice")
        self._complete = False
        self._waiting = 0
        self.ended = False

    def add(self, pcm: bytes) -> bool:
        """Add more sound to the end.

        Args:
            pcm (bytes): 24 kHz mono sound.

        Returns:
            bool: False if it already finished playing, so it needs a new Speech.
        """
        with self._lock:
            if self.ended:
                return False
            self._pcm += pcm
            self._complete = False
            self._waiting = 0
            return True

    def complete(self) -> None:
        """Say that no more sound is coming."""
        with self._lock:
            self._complete = True

    def cut_off(self) -> None:
        """Stop talking right away."""
        with self._lock:
            self._pcm.clear()
            self.ended = True

    def read(self) -> bytes:
        """Return the next 20 ms for Discord (called by discord.py on another thread).

        Returns:
            bytes: A sound packet, or b"" at the end.
        """
        size = _SpokenEncoder.FRAME_SIZE
        with self._lock:
            if self.ended:
                return b""
            if len(self._pcm) < size and not (self._complete and self._pcm):
                self._waiting += 1
                if self._complete or self._waiting > _MAX_WAITING_FRAMES:
                    self.ended = True
                    return b""
                return opus.OPUS_SILENCE
            frame = bytes(self._pcm[:size]).ljust(size, b"\0")
            del self._pcm[:size]
        return self._encoder.encode(frame, _SpokenEncoder.SAMPLES_PER_FRAME)

    def is_opus(self) -> bool:
        """Tell discord.py the sound is already in Discord's format.

        Returns:
            bool: Always True.
        """
        return True


class SoundInbox:
    """Hands sound from Discord's thread over to the bot's own loop."""

    def __init__(self, seconds: float = 30):
        """Set up an empty inbox.

        Args:
            seconds (float): About how much sound to keep if nobody collects it.
        """
        self._items: deque[tuple[Any, bytes]] = deque(maxlen=int(seconds * 50))

    def put(self, member: Any, pcm: bytes) -> None:
        """Add a piece of sound.

        Args:
            member (Any): Who's talking.
            pcm (bytes): The sound.
        """
        self._items.append((member, pcm))

    def take(self) -> Optional[tuple[Any, bytes]]:
        """Take out the oldest piece of sound.

        Returns:
            Optional[tuple[Any, bytes]]: (member, sound), or None if it's empty.
        """
        try:
            return self._items.popleft()
        except IndexError:
            return None

    def clear(self) -> None:
        """Throw everything away."""
        self._items.clear()
