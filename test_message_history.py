from examples.message_history import LocalServerReader

server_store = "json/server_store.json"
server_reader = LocalServerReader(server_store)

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
print(f'Message {number_of_messages} in {channels_in_server[0]} is "{message["content"]}", sent at {message["time_sent"]}')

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
if not server_reader.check_presence(servers[0], channels_in_server[0], number_of_messages):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Message Fail: Failed")

print("Message Fail: Passed")

if server_reader.check_presence(servers[0], channels_in_server[0], number_of_messages - 1):
    passed_or_failed = "Passed"
else:
    raise RuntimeError("Message Pass: Failed")

print("Message Pass: Passed")

print()

recent_messages = server_reader.get_recent_messages(servers[0], channels_in_server[0], number_of_messages)
print(f"All recent messages in  the {channels_in_server[0]} channel:\n{recent_messages}")

print()
print("-------------------------------------------")
print()
