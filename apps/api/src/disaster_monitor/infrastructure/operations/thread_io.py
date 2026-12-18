"""Wait for native I/O before releasing locks or handing work to another worker."""

import asyncio
from collections.abc import Callable


async def settled_io[T, **P](
    operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Finish dispatched file or database I/O before acknowledging cancellation."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.wait((task,))
            except asyncio.CancelledError:
                # A shutdown may also cancel a sibling already stopping on failure.
                continue
        if not task.cancelled():
            task.exception()
        raise
