"""Track JSON prefix progress. Final syntax and business validation remain mandatory."""

import json
from collections import deque
from functools import lru_cache
from math import ceil


@lru_cache(maxsize=64)
def samples(model, stage, schema_hash, load_state):  # noqa: ARG001 - arguments partition the LRU cache
    return deque(maxlen=512)


def calibrated_limits(history, remaining):
    """Cold and warm callers supply separate successful observations in seconds."""
    if len(history) < 100:
        return remaining, remaining
    index = ceil(0.99 * len(history)) - 1
    first, gap = zip(*history, strict=True)
    return tuple(min(remaining, 1.25 * sorted(values)[index] or remaining) for values in (first, gap))


class StreamProgress:
    """Bounded incremental scanner for structured object responses.

    Spaces count inside strings. Invalid prefixes stop making progress even if
    transport frames keep arriving. Never retain the whole response here.
    """

    def __init__(self, start, first_timeout, idle_timeout, schema=None):
        self.last = start
        self.first_timeout = first_timeout
        self.idle_timeout = idle_timeout
        self.started = False
        self.gap = 0.0
        self.schema = schema or {}
        self.stack = []
        self.state = "value"
        self.current = self.schema
        self.string = None
        self.limit = 0
        self.escape = False
        self.scalar = ""
        self.invalid = False
        self.blanks = 0

    @property
    def complete(self):
        return self.state == "done" and not self.invalid

    def remaining(self, now):
        limit = self.idle_timeout if self.started else self.first_timeout
        return max(0.0, self.last + limit - now)

    def expired(self, now):
        return self.invalid or self.remaining(now) <= 0

    def feed(self, fragment: str, now: float) -> None:
        for char in fragment:
            if self.invalid:
                break
            if self.string is None and char in " \t\n\r":
                self.blanks += 1
                continue
            if self.blanks and self.scalar and char not in ",]}":
                self.invalid = True
                break
            self.blanks = 0
            if not self.advance(char):
                self.invalid = True
                break
            if self.started:
                self.gap = max(self.gap, now - self.last)
            self.started = True
            self.last = now

    def resolve(self, node):
        if "$ref" in node:
            return self.schema.get("$defs", {}).get(node["$ref"].split("/")[-1], {})
        if "anyOf" in node:
            variants = [v for v in node["anyOf"] if v.get("type") != "null"]
            if len(variants) == 1:
                return self.resolve(variants[0])
        return node

    def finish(self):
        self.state = "separator" if self.stack else "done"

    def quoted(self, char):
        assert self.string is not None
        if char == '"' and not self.escape:
            try:
                text = json.loads('"' + "".join(self.string) + '"')
            except ValueError:
                return False
            if len(text) > self.limit:
                return False
            self.string = None
            if self.state in ("key", "first_key"):
                self.current = self.stack[-1][1].get("properties", {}).get(text, {})
                self.state = "colon"
            else:
                self.finish()
            return True
        self.string.append(char)
        self.escape = char == "\\" and not self.escape
        return ord(char) >= 32 and len(self.string) <= 12 * self.limit

    def advance(self, char):
        if self.string is not None:
            return self.quoted(char)
        if self.scalar:
            if char not in ",]}":
                self.scalar += char
                if self.scalar[0] in "tfn":
                    return any(s.startswith(self.scalar) for s in ("true", "false", "null"))
                return len(self.scalar) <= 64 and char in "0123456789.eE+-"
            try:
                json.loads(self.scalar)
            except ValueError:
                return False
            self.scalar = ""
            self.finish()
        if char in "]}":
            if not self.stack or self.state not in ("separator", "first_key", "first_item"):
                return False
            opener, _ = self.stack.pop()
            self.finish()
            return char == ("}" if opener == "{" else "]")
        if self.state == "separator":
            opener, node = self.stack[-1]
            self.state = "key" if opener == "{" else "value"
            self.current = node.get("items", {})
            return char == ","
        if self.state == "colon":
            self.state = "value"
            return char == ":"
        if self.state == "done":
            return False
        key = self.state in ("key", "first_key")
        node = self.resolve(self.current)
        if char == '"':
            self.string = []
            self.limit = 256 if key else min(16384, node.get("maxLength", 16384))
            return True
        if key:
            return False
        if char in "[{":
            if len(self.stack) >= 64:
                return False
            self.stack.append((char, node))
            self.state = "first_key" if char == "{" else "first_item"
            self.current = node.get("items", {})
            return True
        self.scalar = char
        return char in "tfn-0123456789"
