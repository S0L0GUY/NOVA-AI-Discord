from classes.message_history import LocalServerReader, LocalServerManager

server_store = "json/server_store.json"
server_reader = LocalServerReader(server_store)
server_manager = LocalServerManager(server_store)

print("----- LocalServerReader -----------------------------------")

servers = server_reader.get_servers()
print(f"Current servers:\n{servers}")

channels_in_server = server_reader.get_server_channels(servers[0])
print(f"Channels in {servers[0]}:\n{channels_in_server}")

number_of_messages = server_reader.get_channel_message_count(
    servers[0], channels_in_server[0]
)
print(
    f"The most recent message in the {channels_in_server} channel is {number_of_messages}"
)

message = server_reader.get_channel_message(
    servers[0], channels_in_server[0], number_of_messages - 1
)
print(
    f'Message {number_of_messages} in {channels_in_server[0]} is "{message["content"]}", sent at {message["time_sent"]}'
)

print()

# Server
if not server_reader.check_presence(" "):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Server fail: Failed")

print("Server Fail: Passed")

if server_reader.check_presence(servers[0]):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Server pass: Failed")

print("Server Pass: Passed")

# Channel
if not server_reader.check_presence(servers[0], " "):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Channel Fail: Failed")

print("Channel Fail: Passed")

if server_reader.check_presence(servers[0], channels_in_server[0]):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Channel Pass: Failed")

print("Channel Pass: Passed")


# Message
if not server_reader.check_presence(
    servers[0], channels_in_server[0], number_of_messages
):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Message Fail: Failed")

print("Message Fail: Passed")

if server_reader.check_presence(
    servers[0], channels_in_server[0], number_of_messages - 1
):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Message Pass: Failed")

print("Message Pass: Passed")

print()

recent_messages = server_reader.get_recent_messages(
    servers[0], channels_in_server[0], number_of_messages
)
print(
    f"All recent messages in  the {channels_in_server[0]} channel:\n{recent_messages}"
)

print()
print("----- LocalServerManager ----------------------------------")
print()

test_message = {
    "username": "user",
    "time_sent": "2024-01-01T12:00:00",
    "content": "hello",
}
test_store = {"Test Server": {"general": [test_message]}}

manager = LocalServerManager(test_store)
if manager._check_presence("Test Server", "general", 0):
    print("Manager presence pass: Passed")
else:
    raise RuntimeError("Manager presence pass: Failed")

if not manager._check_presence("Missing Server"):
    print("Manager missing server: Passed")
else:
    raise RuntimeError("Manager missing server: Failed")

manager = LocalServerManager(test_store)
manager.add_server({"New Server": {"general": []}})
if "New Server" in manager.local_server_store:
    print("Manager add server: Passed")
else:
    raise RuntimeError("Manager add server: Failed")

try:
    manager.add_server({})
except RuntimeError:
    print("Manager invalid server: Passed")
else:
    raise RuntimeError("Manager invalid server: Failed")

manager = LocalServerManager(test_store)
manager.add_server_channel("Test Server", "new-channel")
if "new-channel" in manager.local_server_store["Test Server"]:
    print("Manager add channel: Passed")
else:
    raise RuntimeError("Manager add channel: Failed")

manager = LocalServerManager(test_store)
manager.add_channel_message("Test Server", "general", test_message)
if len(manager.local_server_store["Test Server"]["general"]) == 2:
    print("Manager add message: Passed")
else:
    raise RuntimeError("Manager add message: Failed")

manager = LocalServerManager(test_store)
manager.delete_server("Test Server")
if "Test Server" not in manager.local_server_store:
    print("Manager delete server: Passed")
else:
    raise RuntimeError("Manager delete server: Failed")

manager = LocalServerManager(test_store)
manager.delete_server_channel("Test Server", "general")
if "general" not in manager.local_server_store["Test Server"]:
    print("Manager delete channel: Passed")
else:
    raise RuntimeError("Manager delete channel: Failed")

manager = LocalServerManager(test_store)
manager.delete_channel_message("Test Server", "general", 0)
if not manager.local_server_store["Test Server"]["general"]:
    print("Manager delete message: Passed")
else:
    raise RuntimeError("Manager delete message: Failed")
