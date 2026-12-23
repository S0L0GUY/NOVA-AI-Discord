"""Tests for describing tools to the model and fixing up its calls."""

from classes.tool_calls import coerce_args, result_text, tool_schema


class Tools:
    """Tools like NOVA's."""

    def __init__(self):
        self.sent = []

    async def send_message(self, content: str, reply_to: int = 0) -> str:
        """Post your message in the channel.

        Args:
            content: The message.
            reply_to: The #number of a message to reply to, or 0 for a normal message.
        """
        self.sent.append((content, reply_to))
        return "Sent."

    def save_memory(self, content: str, importance: int = 1) -> str:
        """Save a memory."""
        return f"saved {content} at {importance}"


def test_tool_schema_reads_types_and_docstring():
    schema = tool_schema(Tools().send_message)["function"]
    assert schema["name"] == "send_message"
    assert schema["description"] == "Post your message in the channel."
    props = schema["parameters"]["properties"]
    assert props["content"] == {"type": "string", "description": "The message."}
    assert props["reply_to"]["type"] == "integer"
    assert schema["parameters"]["required"] == ["content"]


def test_arguments_are_fixed_up():
    fixed = coerce_args(Tools().save_memory, '{"content": 5, "importance": "3", "made_up": 1}')
    assert fixed == {"content": "5", "importance": 3}
    assert coerce_args(Tools().save_memory, "not json") == {}


def test_results_become_text():
    assert result_text("ok") == "ok"
    assert result_text({"a": [1]}) == '{"a": [1]}'
