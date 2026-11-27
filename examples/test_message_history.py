import json

server_store = "json/server_store.json"


class LocalServerReader:
    def __init__(self):
        self.local_server_store = self._update_local_server_copy
        self.LocalServerManager = LocalServerManager()

    def _update_local_server_copy(self):
        # Reads the live copy of the server, and updates the local copy
        self.local_server_store = self.LocalServerManager.get_server_copy()

    def _check_presence(self, server = None, channel = None, message = None):
        pass

    def get_servers(self):
        # Gets a list of all available servers
        return list(server_store.keys())

    def get_server_channels(self, server):
        # Gets a list of all available channels in a server
        pass

    def get_channel_message(self, server, channel, message_number):
        # Gets a specific message from a specific channel (oldest-newest)
        pass

    def get_channel_message_count(self, server, channel):
        # Gets the number of messages sent in a channel
        pass

    def get_recent_messages(self, server, channel, messages):
        output = []
        for i in range(messages):
            output.append(self.get_channel_message(server, channel, i))

        return output


class LocalServerManager:
    def __init__(self):
        pass

    def _check_presence(self, server, channel, message):
        # Checks the presence of a server, channel, or specific message
        pass

    def _get_channel_message_count(self, server, channel):
        # Gets the number of messages sent in a channel
        pass

    def get_server_copy(self):
        # Looks at json/server_store.json and returns a copy of the server store
        return json.loads(json.dumps(server_store))

    def add_server(self):
        return list(server_store.keys())

    def add_server_channel(self, server):
        # Gets a list of all available channels in a server
        pass

    def add_channel_message(self, server, channel, message_number):
        # Gets a specific message from a specific channel (oldest-newest)
        pass

    def delete_server(self):
        return list(server_store.keys())

    def delete_server_channel(self, server):
        # Gets a list of all available channels in a server
        pass

    def delete_channel_message(self, server, channel, message_number):
        # Gets a specific message from a specific channel (oldest-newest)
        pass


server_copy = LocalServerManager().get_server_copy()

message_1 = server_copy[0][0][0]
message_1_data = message_1[0] + ": "
message_1_data += message_1[0] + "; "
message_1_data += message_1[0]
print(message_1_data)

message_2 = server_copy[0][0][0]
message_2_data = message_2[0] + ": "
message_2_data += message_2[0] + "; "
message_2_data += message_2[0]
print(message_2_data)
