import asyncio
import os


def test_windows_event_loop_policy():
    if os.name == "nt":
        policy = asyncio.get_event_loop_policy()
        print(f"\nEvent loop policy: {type(policy).__name__}")

        assert isinstance(
            policy,
            asyncio.WindowsSelectorEventLoopPolicy,
        )