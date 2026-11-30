"""Small example: ask an LM Studio model one question and print the answer."""

import lmstudio as lms

# TODO: Move to constant
SERVER_API_HOST = "localhost:1234"
model = None  # Leave blank to use first loaded model
system_prompt = "You are a helpful assistant."


try:
    if lms.Client.is_valid_api_host(SERVER_API_HOST):
        print(f"An LM Studio API server instance is available at {SERVER_API_HOST}")
    else:
        print(f"No LM Studio API server instance found at {SERVER_API_HOST}")

        api_host = lms.Client.find_default_local_api_host()
        if api_host is not None:
            print(f"An LM Studio API server instance is available at {api_host}")
        else:
            print("No LM Studio API server instance found on any of the default local ports")
            raise RuntimeError(f"`api_host` is {api_host}`; Program failed to find a valid API host")

    if model:
        model = lms.llm(model)
    else:
        model = lms.llm()
except Exception as e:
    raise RuntimeError(e) from e

chat = lms.Chat(system_prompt)
chat.add_user_message("What is the meaning of life?")

# The `chat` object is created in the previous step.
result = model.respond(chat)

print(result)
