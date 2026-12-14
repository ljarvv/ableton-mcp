"""Short-lived, one-use previews shared by compact production tools."""
import json
import secrets
import threading
import time

from mcp.server.fastmcp.exceptions import ToolError


async def check_stopped(send):
    """Check before consuming the preview. Each mutation still needs require_stopped."""
    try:
        status = await send("get_session_info", require_stopped=True)
        if status["is_playing"]:
            raise ToolError("Stop playback before committing.")
        return status
    except ToolError as error:
        raise ToolError(f"{error} No edit sent. Preview token not consumed.") from error


def _pack(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as error:
        raise ToolError("Preview needs finite, JSON-compatible arguments") from error


class PreviewCache:
    """Store only data, never code or Live objects. Call check after re-reading targets."""

    MAX_PLANS = 8
    MAX_BYTES = 512 * 1024
    TTL = 600

    def __init__(self):
        self._plans = {}
        self._lock = threading.Lock()

    @staticmethod
    def _arguments(args):
        data = _pack({key: value for key, value in args.items() if value is not None})
        if len(data) > PreviewCache.MAX_BYTES:
            raise ToolError("Preview too large. Split it into smaller sections.")
        return data

    def issue(self, kind, args, state):
        data = _pack([args, state])
        if state is None or len(data) > self.MAX_BYTES:
            raise ToolError("Preview missing target state or too large. Use a smaller section.")
        token = secrets.token_hex(12)
        with self._lock:
            now = time.monotonic()
            while self._plans:
                oldest = next(iter(self._plans))
                if len(self._plans) < self.MAX_PLANS and self._plans[oldest][1] > now:
                    break
                del self._plans[oldest]
            self._plans[token] = (kind, now + self.TTL, data)
        return token

    def take(self, kind, commit, args):
        """Consume before target revalidation or mutation. A failed write cannot reuse a token."""
        submitted = self._arguments(args)
        if commit is None:
            return args, None
        with self._lock:
            plan = self._plans.pop(commit, None)
        if not plan or plan[0] != kind or plan[1] <= time.monotonic():
            raise ToolError("Unknown, expired or used commit. Preview again on this server.")
        original, expected = json.loads(plan[2])
        if submitted != b"{}" and self._arguments(original) != submitted:
            raise ToolError("Arguments changed. Preview again or pass only the commit token.")
        return original, expected

    @staticmethod
    def check(expected, state):
        if _pack(expected) != _pack(state):
            raise ToolError("Target changed since preview. Inspect it and preview again.")
