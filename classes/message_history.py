"""Reads and writes the server store: the JSON file of servers, channels and messages."""

import json
import os
from typing import Optional


class LocalServerReader:
    """Reads servers, channels and messages from the server store."""

    def __init__(self, server_store_location):
        """Open the server store for reading.

        Args:
            server_store_location (str | os.PathLike | dict): Path to the server store
                JSON file, or an in-memory store (used by the tests).
        """
        self.LocalServerManager = LocalServerManager(server_store_location)
        self.local_server_store = self._update_local_server_copy()

    def _update_local_server_copy(self) -> dict:
        """Refresh the cached copy of the local server store.

        Requests the latest server data from :class:`LocalServerManager` and
        assigns it to ``self.local_server_store``.

        Returns:
            dict: The updated server store copy.
        """
        self.local_server_store = self.LocalServerManager.get_server_copy()
        return self.local_server_store

    def check_presence(self, server: str, channel: Optional[str] = None, message: Optional[int] = None) -> bool:
        """Check to see if a server, channel, or message exists (in that order).

        Goes down the list to see if something exists, if you are checking a
        channel, then you must pass a server, and if you are checking a message,
        you must pass a server and a channel.

        Args:
            server (str): The name of the server to check.
            channel (Optional[str]): The name of the channel to check.
            message (Optional[int]): The index of the message to check.

        Returns:
            bool: If the value exists.
        """
        self._update_local_server_copy()

        if not server:
            raise RuntimeError("Invalid Format")
        if server not in self.local_server_store:
            return False

        if channel is not None:
            if channel not in self.local_server_store[server]:
                return False

            if message is not None:
                messages = self.local_server_store[server][channel]
                return message in range(len(messages))

            return True

        return True

    def get_servers(self) -> list:
        """Return the names of all servers in the cached store.

        Raises:
            RuntimeError: If the store contains no servers.

        Returns:
            List: All of the accessible servers
        """
        self._update_local_server_copy()

        if self.local_server_store:
            return list(self.local_server_store.keys())
        raise RuntimeError(f"Servers has a value of: {self.local_server_store}")

    def get_server_channels(self, server) -> list:
        """Return the names of all channels in a server.

        Args:
            server (str): The name of the server.

        Returns:
            list: The names of the available channels in the server.
        """
        self._update_local_server_copy()

        return list(self.local_server_store[server].keys())

    def get_channel_message(self, server, channel, message_number) -> dict:
        """Return a message from a channel.

        Args:
            server (str): The name of the server.
            channel (str): The name of the channel.
            message_number (int): The zero-based index of the message.

        Returns:
            Dict: The message stored at the requested position.
        """
        self._update_local_server_copy()

        return self.local_server_store[server][channel][message_number]

    def get_channel_message_count(self, server, channel) -> int:
        """Return the number of messages in a channel.

        Args:
            server (str): The name of the server.
            channel (str): The name of the channel.

        Returns:
            int: The number of messages in the channel.
        """
        self._update_local_server_copy()

        return len(self.local_server_store[server][channel])

    def get_recent_messages(self, server, channel, messages) -> list:
        """Return a requested number of recent messages from a channel.

        Args:
            server (str): The name of the server.
            channel (str): The name of the channel.
            messages (int): The number of recent messages to retrieve.

        Returns:
            list: Messages from the channel, ordered from oldest to newest.
        """
        self._update_local_server_copy()

        output = []
        for i in range(messages - 1):
            output.append(self.get_channel_message(server, channel, i))

        return output


class LocalServerManager:
    """Reads and changes the server store (a JSON file of servers, channels and messages)."""

    def __init__(self, server_store_location):
        """Open the server store for reading and writing.

        Args:
            server_store_location (str | os.PathLike | dict): Path to the server store
                JSON file, or an in-memory store (used by the tests).
        """
        self.server_store_location = server_store_location
        # The first time the bot runs (e.g. on a new server) there's no store yet.
        if isinstance(server_store_location, (str, os.PathLike)) and not os.path.exists(server_store_location):
            os.makedirs(os.path.dirname(server_store_location) or ".", exist_ok=True)
            self.delete_database()  # Writes an empty store.
        self.local_server_store = self._update_local_server_copy()

    def _update_local_server_copy(self) -> dict:
        """Refresh the cached copy of the local server store.

        Requests the latest server data from :class:`LocalServerManager` and
        assigns it to ``self.local_server_store``.

        Returns:
            dict: The updated server store copy.
        """
        self.local_server_store = self.get_server_copy()
        return self.local_server_store

    def _update_real_server_store(self) -> None:
        """Write the cached store back to its JSON file.

        Does nothing when the store lives in memory instead of in a file.
        """
        if isinstance(self.server_store_location, (str, os.PathLike)):
            with open(self.server_store_location, "w", encoding="utf-8") as store_file:
                json.dump(self.local_server_store, store_file, indent=4)

    def _check_presence(self, server: str, channel: Optional[str] = None, message: Optional[int] = None) -> bool:
        """Check to see if a server, channel, or message exists (in that order).

        Goes down the list to see if something exists, if you are checking a
        channel, then you must pass a server, and if you are checking a message,
        you must pass a server and a channel.

        Args:
            server (str): The name of the server to check.
            channel (Optional[str]): The name of the channel to check.
            message (Optional[int]): The index of the message to check.

        Returns:
            bool: If the value exists.
        """
        self._update_local_server_copy()

        if not server:
            raise RuntimeError("Invalid Format")
        if server not in self.local_server_store:
            return False

        if channel is not None:
            if channel not in self.local_server_store[server]:
                return False

            if message is not None:
                messages = self.local_server_store[server][channel]
                return message in range(len(messages))

            return True

        return True

    def get_server_copy(self) -> dict:
        """Load a server store from its file path or copy an in-memory store.

        Returns:
            dict: The server store data.

        Raises:
            json.JSONDecodeError: If a file-backed store contains invalid JSON.
        """
        if isinstance(self.server_store_location, (str, os.PathLike)):
            with open(self.server_store_location, encoding="utf-8") as store_file:
                return json.load(store_file)

        return json.loads(json.dumps(self.server_store_location))

    def add_server(self, server_contents: dict) -> None:
        """Add or replace one or more servers in the server store.

        Args:
            server_contents (dict): Server names mapped to channel mappings.

        Raises:
            RuntimeError: If the server contents do not match the expected format.
        """
        self._update_local_server_copy()

        if not isinstance(server_contents, dict) or not server_contents:
            raise RuntimeError("Invalid Format")

        for server, channels in server_contents.items():
            if not isinstance(server, str) or not server:
                raise RuntimeError("Invalid Format")
            if not isinstance(channels, dict) or not channels:
                raise RuntimeError("Invalid Format")

            for channel, messages in channels.items():
                if not isinstance(channel, str) or not channel:
                    raise RuntimeError("Invalid Format")
                if not isinstance(messages, list):
                    raise RuntimeError("Invalid Format")

                for message in messages:
                    valid_message = (
                        isinstance(message, dict)
                        and isinstance(message.get("username"), str)
                        and isinstance(message.get("time_sent"), str)
                        and isinstance(message.get("content"), str)
                    )
                    if not valid_message:
                        raise RuntimeError("Invalid Format")

        self.local_server_store.update(server_contents)
        self._update_real_server_store()

    def add_server_channel(self, server, channel):
        """Add an empty channel to an existing server.

        Args:
            server (str): The name of the existing server.
            channel (str): The name of the channel to add.

        Raises:
            RuntimeError: If the arguments are invalid or the channel exists.
        """
        self._update_local_server_copy()

        valid_server = isinstance(server, str) and bool(server)
        valid_channel = isinstance(channel, str) and bool(channel)
        server_exists = valid_server and server in self.local_server_store
        channel_exists = valid_channel and server_exists and channel in self.local_server_store[server]
        if not valid_server or not valid_channel or not server_exists or channel_exists:
            raise RuntimeError("Invalid Format")

        self.local_server_store[server][channel] = []
        self._update_real_server_store()

    def add_channel_message(self, server, channel, message_number):
        """Append a message to an existing channel.

        Args:
            server (str): The name of the existing server.
            channel (str): The name of the existing channel.
            message_number (dict): A message containing username, time_sent, and content.

        Raises:
            RuntimeError: If the arguments or message format are invalid.
        """
        self._update_local_server_copy()

        valid_server = isinstance(server, str) and bool(server)
        valid_channel = isinstance(channel, str) and bool(channel)
        server_exists = valid_server and server in self.local_server_store
        channel_exists = valid_channel and server_exists and channel in self.local_server_store[server]
        valid_message = (
            isinstance(message_number, dict)
            and isinstance(message_number.get("username"), str)
            and isinstance(message_number.get("time_sent"), str)
            and isinstance(message_number.get("content"), str)
        )
        if not server_exists or not channel_exists or not valid_message:
            raise RuntimeError("Invalid Format")

        self.local_server_store[server][channel].append(message_number)
        self._update_real_server_store()

    def delete_server(self, server):
        """Delete an existing server and all of its channels.

        Args:
            server (str): The name of the server to delete.

        Raises:
            RuntimeError: If the server name is invalid or does not exist.
        """
        self._update_local_server_copy()

        valid_server = isinstance(server, str) and bool(server)
        if not valid_server or server not in self.local_server_store:
            raise RuntimeError("Invalid Format")

        del self.local_server_store[server]
        self._update_real_server_store()

    def delete_server_channel(self, server, channel):
        """Delete a channel and its messages from an existing server.

        Args:
            server (str): The name of the existing server.
            channel (str): The name of the channel to delete.

        Raises:
            RuntimeError: If the server or channel is invalid or does not exist.
        """
        self._update_local_server_copy()

        valid_server = isinstance(server, str) and bool(server)
        valid_channel = isinstance(channel, str) and bool(channel)
        server_exists = valid_server and server in self.local_server_store
        channel_exists = valid_channel and server_exists and channel in self.local_server_store[server]
        if not server_exists or not channel_exists:
            raise RuntimeError("Invalid Format")

        del self.local_server_store[server][channel]
        self._update_real_server_store()

    def delete_channel_message(self, server, channel, message_number):
        """Delete a message at a zero-based index from a channel.

        Args:
            server (str): The name of the existing server.
            channel (str): The name of the existing channel.
            message_number (int): The zero-based message index to delete.

        Raises:
            RuntimeError: If the location or message index is invalid.
        """
        self._update_local_server_copy()

        valid_server = isinstance(server, str) and bool(server)
        valid_channel = isinstance(channel, str) and bool(channel)
        server_exists = valid_server and server in self.local_server_store
        channel_exists = valid_channel and server_exists and channel in self.local_server_store[server]
        valid_index = isinstance(message_number, int) and not isinstance(message_number, bool)
        index_exists = (
            valid_index and channel_exists and message_number in range(len(self.local_server_store[server][channel]))
        )
        if not server_exists or not channel_exists or not index_exists:
            raise RuntimeError("Invalid Format")

        del self.local_server_store[server][channel][message_number]
        self._update_real_server_store()

    def delete_database(self) -> None:
        """Delete the entire server store, including all servers, channels, and messages.

        Raises:
            RuntimeError: If the server store location is invalid.
        """
        if isinstance(self.server_store_location, (str, os.PathLike)):
            with open(self.server_store_location, "w", encoding="utf-8") as store_file:
                json.dump({}, store_file, indent=4)

    def upload_server(self, server: dict) -> None:
        """Upload a server to the server store, replacing any existing server with the same name.

        Args:
            server (dict): A dictionary representing the server to upload.

        Raises:
            RuntimeError: If the server format is invalid or the server store location is invalid.
        """
        if isinstance(self.server_store_location, (str, os.PathLike)):
            with open(self.server_store_location, "w", encoding="utf-8") as store_file:
                json.dump(server, store_file, indent=4)
