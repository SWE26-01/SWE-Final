import pytest

from .support import Stack, start_stack

RUN = "evc0ffee"


@pytest.fixture
async def stack():
    """Fake Hub + Collector, fake LG Home Agent and the three partners, connected and reset."""
    s: Stack = await start_stack()
    try:
        yield s
    finally:
        await s.close()


@pytest.fixture
async def evening(stack: Stack):
    """The stack after /sim/reset of run RUN, with the setup's events and calls forgotten."""
    await stack.reset(RUN)
    stack.cloud.events.clear()
    stack.root.requests.clear()
    return stack
