import json
import os
from typing import Optional


class LocalServerReader:
    def __init__(self, server_store_location):
        """Initialise local variables."""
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

    def check_presence(
        self, server: str, channel: Optional[str] = None, message: Optional[int] = None
    ) -> bool:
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
        return list(self.local_server_store[server].keys())

    def get_channel_message(
            self, server, channel, message_number
    ) -> dict:
        """Return a message from a channel.

        Args:
            server (str): The name of the server.
            channel (str): The name of the channel.
            message_number (int): The zero-based index of the message.

        Returns:
            Dict: The message stored at the requested position.
        """
        return self.local_server_store[server][channel][message_number]

    def get_channel_message_count(self, server, channel) -> int:
        """Return the number of messages in a channel.

        Args:
            server (str): The name of the server.
            channel (str): The name of the channel.

        Returns:
            int: The number of messages in the channel.
        """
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
        output = []
        for i in range(messages - 1):
            output.append(self.get_channel_message(server, channel, i))

        return output


class LocalServerManager:
    def __init__(self, server_store_location):
        self.server_store_location = server_store_location

    def _check_presence(self, server, channel, message):
        # Checks the presence of a server, channel, or specific message
        pass

    def _get_channel_message_count(self, server, channel):
        # Gets the number of messages sent in a channel
        pass

    def get_server_copy(self):
        """Load a server store from its file path or copy an in-memory store."""
        if isinstance(self.server_store_location, (str, os.PathLike)):
            with open(self.server_store_location, encoding="utf-8") as store_file:
                return json.load(store_file)

        return json.loads(json.dumps(self.server_store_location))

    def add_server(self):
        return list(self.server_store_location.keys())

    def add_server_channel(self, server):
        # Gets a list of all available channels in a server
        pass

    def add_channel_message(self, server, channel, message_number):
        # Gets a specific message from a specific channel (oldest-newest)
        pass

    def delete_server(self):
        return list(self.server_store_location.keys())

    def delete_server_channel(self, server):
        # Gets a list of all available channels in a server
        pass

    def delete_channel_message(self, server, channel, message_number):
        # Gets a specific message from a specific channel (oldest-newest)
        pass
