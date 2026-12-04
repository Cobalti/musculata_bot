"""Ограничивает частоту действий каждого пользователя в скользящем окне."""

import time
from collections import defaultdict, deque

from config import RATE_LIMIT_MAX_ACTIONS, RATE_LIMIT_WINDOW_SECONDS

_history: dict[int, deque] = defaultdict(deque)


def is_rate_limited(user_id: int) -> bool:
    now = time.monotonic()
    q = _history[user_id]
    while q and now - q[0] > RATE_LIMIT_WINDOW_SECONDS:
        q.popleft()
    if len(q) >= RATE_LIMIT_MAX_ACTIONS:
        return True
    q.append(now)
    return False
