"""Polite HTTP fetching shared by all adapters.

One session per run: identifies the project + contact in the User-Agent,
enforces a minimum delay between requests, honors each site's robots.txt
Crawl-delay (per origin, e.g. Doc Films asks for 10 s), and refuses to fetch
URLs that a site's robots.txt disallows.
"""

from __future__ import annotations

import time
import urllib.robotparser
from urllib.parse import urlparse

import requests

USER_AGENT = (
    "HeartlandCinemapBot/0.1 "
    "(+https://github.com/messhart/heartlandcinemap; contact: dyfttym@protonmail.ch)"
)

MIN_DELAY_S = 1.0
TIMEOUT_S = 30


class RobotsDisallowed(RuntimeError):
    pass


class PoliteSession:
    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.headers["User-Agent"] = USER_AGENT
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._last_request = 0.0
        self._last_by_origin: dict[str, float] = {}

    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser:
        # Fetch robots.txt with OUR session (honest UA) instead of rp.read():
        # robotparser fetches with urllib's default UA, which CDNs like
        # Cloudflare 403, and it wrongly maps that 403 to "disallow all".
        # RFC 9309: 4xx (unavailable) -> allowed; 5xx (unreachable) -> disallowed.
        origin = "{0.scheme}://{0.netloc}".format(urlparse(url))
        if origin not in self._robots:
            rp = urllib.robotparser.RobotFileParser(origin + "/robots.txt")
            try:
                resp = self._session.get(origin + "/robots.txt", timeout=TIMEOUT_S)
                if resp.status_code >= 500:
                    rp.disallow_all = True
                elif resp.status_code >= 400:
                    rp.allow_all = True
                else:
                    # SPAs that serve their HTML shell for every path yield no
                    # valid directives here, which correctly parses to "no rules"
                    rp.parse(resp.text.splitlines())
            except OSError:
                rp.disallow_all = True  # network failure: err on the polite side
            self._robots[origin] = rp
        return self._robots[origin]

    def _throttled(self, method: str, url: str, **kwargs) -> requests.Response:
        robots = self._robots_for(url)
        if not robots.can_fetch(USER_AGENT, url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        origin = "{0.scheme}://{0.netloc}".format(urlparse(url))
        crawl_delay = float(robots.crawl_delay(USER_AGENT) or 0)
        now = time.monotonic()
        wait = max(
            MIN_DELAY_S - (now - self._last_request),
            crawl_delay - (now - self._last_by_origin.get(origin, float("-inf"))),
        )
        if wait > 0:
            time.sleep(wait)
        self._last_request = self._last_by_origin[origin] = time.monotonic()
        resp = self._session.request(method, url, timeout=TIMEOUT_S, **kwargs)
        resp.raise_for_status()
        return resp

    def get(self, url: str) -> requests.Response:
        return self._throttled("GET", url)

    def post(self, url: str, json: dict, headers: dict | None = None) -> requests.Response:
        return self._throttled("POST", url, json=json, headers=headers)
