"""
Concurrency helpers

Data fetching is network-bound (Yahoo Finance), so a small thread pool gives a
near-linear speedup for multi-ticker commands. Keep worker counts modest:
Yahoo rate-limits aggressive clients.
"""

from collections.abc import Callable, Generator, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed

DEFAULT_WORKERS = 4


def run_concurrently[T, R](
    fn: Callable[[T], R],
    items: Iterable[T],
    workers: int = DEFAULT_WORKERS,
) -> Generator[tuple[T, R | None, Exception | None]]:
    """
    Apply fn to each item on a thread pool, yielding results as they complete.

    Exceptions are captured per item rather than raised, so one bad ticker
    doesn't abort a batch.

    Yields:
        (item, result, None) on success or (item, None, exception) on failure,
        in completion order (not input order).
    """
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        for item in items:
            try:
                yield item, fn(item), None
            except Exception as e:
                yield item, None, e
        return

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {pool.submit(fn, item): item for item in items}
        for future in as_completed(futures):
            item = futures[future]
            try:
                yield item, future.result(), None
            except Exception as e:
                yield item, None, e
    except BaseException:
        # Ctrl-C, or the caller stopped early: drop the queued items instead
        # of fetching every one of them first. Running calls finish on their own.
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
