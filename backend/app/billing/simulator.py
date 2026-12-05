import asyncio

from ..session import DemoSession


async def read_balance(session: DemoSession) -> int | None:
    # A short wait makes the progress event observable during local integration.
    await asyncio.sleep(0.25)
    return {"A": 0, "B": 30_000, "missing": None}[session.subscriber]
