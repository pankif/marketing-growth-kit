"""Small robots.txt policy for the audit. No network access."""

from fnmatch import fnmatchcase
import math
import re
from urllib.parse import quote, urlsplit

BOT = "GrowthKitBot"
AGENTS = (BOT, "Googlebot", "Yandex", "OAI-SearchBot")


def normalize(value):
    # Compare UTF-8 bytes consistently. Do not equate %2F with a path separator.
    def decode(match):
        c = chr(int(match[1], 16))
        return c if c.isascii() and (c.isalnum() or c in "-._~") else match[0].upper()

    return re.sub(r"%([0-9a-fA-F]{2})", decode, quote(value, safe="/%*?$&=;:+,()!@'"))


def pattern(value):
    text = normalize(value)
    glob = text.removesuffix("$").replace("[", "[[]").replace("?", "[?]")
    return glob if text.endswith("$") else glob + "*"


class Robots:
    def __init__(self, source):
        self.sitemaps = []
        groups = {}
        names = []
        started = False
        for line in source.lstrip("\ufeff").splitlines():
            field, sep, value = line.partition("#")[0].partition(":")
            if not sep:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "sitemap" and value:
                self.sitemaps.append(value)
            elif field == "user-agent":
                if started:
                    names = []
                    started = False
                if value:
                    names.append(value.lower())
                    groups.setdefault(value.lower(), [])
            elif field in ("allow", "disallow", "crawl-delay"):
                started = True
                if value:
                    for name in names:
                        groups[name].append((field, value))

        self.delay = 0
        self.rules = {}
        for agent in AGENTS:
            rules = []
            for field, value in groups.get(agent.lower(), groups.get("*", [])):
                if field == "crawl-delay":
                    if agent == BOT:
                        delay = float(value)
                        if not math.isfinite(delay) or delay < 0:
                            raise ValueError
                        self.delay = max(self.delay, delay)
                elif value.startswith(("/", "*")):
                    rules.append((pattern(value), len(normalize(value)), field == "allow"))
            self.rules[agent] = rules

    def blocked(self, url):
        parts = urlsplit(url)
        path = normalize((parts.path or "/") + ("?" + parts.query if parts.query else ""))
        result = []
        for agent, rules in self.rules.items():
            matches = ((size, allow) for glob, size, allow in rules if fnmatchcase(path, glob))
            if not max(matches, default=(0, True))[1]:
                result.append(agent)
        return result
