"""Gets NOVA's Lichess account ready for /chess_with_nova.

Run it once: python setup_lichess.py

It checks the LICHESS_TOKEN in .env and turns the account into a Bot account, after asking.
"""

import asyncio
import sys

import aiohttp
from dotenv import load_dotenv

from classes.lichess import SCOPES, TOKEN_URL, LichessClient, LichessError, lichess_token
from constants import PROJECT_DIR


async def set_up(client: LichessClient, token: str) -> str:
    """Check the token and the account, and upgrade the account if that's still needed.

    Args:
        client (LichessClient): The connection to Lichess.
        token (str): The token from .env.

    Returns:
        str: What to tell the person running this.
    """
    missing = set(SCOPES) - await client.token_scopes(token)
    if missing:
        return (
            f"LICHESS_TOKEN doesn't work, or doesn't allow: {', '.join(sorted(missing))}.\n"
            f"While logged in to NOVA's account, make a new one here, and put it in .env:\n{TOKEN_URL}"
        )
    account = await client.account()
    name = account["username"]
    if account.get("title") == "BOT":
        return f"All set: {name} is a Bot account. Restart NOVA and use /chess_with_nova."
    if account.get("count", {}).get("all", 0):
        return (
            f"{name} has already played games, so Lichess won't make it a Bot account.\n"
            "Make a new Lichess account for NOVA, and a token for that one."
        )
    print(f"This turns the Lichess account {name} into a Bot account FOR GOOD.")
    print("Nobody can play on it by hand afterwards. Only do this with an account made for NOVA.")
    if input(f"Type {name} to go ahead: ").strip().lower() != name.lower():
        return "Nothing was changed."
    await client.upgrade_to_bot()
    return f"Done: {name} is now a Bot account. Restart NOVA and use /chess_with_nova."


async def main() -> int:
    """Run the setup.

    Returns:
        int: 0 if Lichess could be asked, 1 if not.
    """
    load_dotenv(PROJECT_DIR / ".env")
    token = lichess_token()
    if not token:
        print(f"There's no LICHESS_TOKEN in .env yet. While logged in to NOVA's account, make one here:\n{TOKEN_URL}")
        return 1
    client = LichessClient(token)
    try:
        print(await set_up(client, token))
        return 0
    except LichessError as error:
        print(error)
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        print(f"Couldn't reach Lichess: {error!r}")
    finally:
        await client.close()
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
