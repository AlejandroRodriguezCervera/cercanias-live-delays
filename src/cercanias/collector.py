"""Polling collector: fetch GTFS-RT feeds on an interval and land them in bronze.

The feeds are snapshots, not event streams, so the collector turns them into a
stream by polling. It skips a snapshot when the feed header timestamp has not
changed (the publisher refreshes roughly every 20-30 s), retries transient
errors with backoff, and flushes to Parquet every ``flush_every`` seconds.
"""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from .config import Settings
from .feeds import FEEDS, PARSERS, decode, feed_timestamp
from .storage import BronzeWriter

log = logging.getLogger(__name__)


@dataclass
class FeedStats:
    fetched: int = 0
    unchanged: int = 0
    errors: int = 0
    rows: int = 0


@dataclass
class Collector:
    settings: Settings
    feeds: tuple[str, ...] = FEEDS
    flush_every_s: float = 300.0
    client: httpx.Client | None = None
    on_flush: Callable[[], None] | None = None
    stats: dict[str, FeedStats] = field(default_factory=dict)
    _last_ts: dict[str, datetime | None] = field(default_factory=dict)
    _stop: bool = False

    def __post_init__(self) -> None:
        self.writer = BronzeWriter(self.settings.bronze_dir)
        self.client = self.client or httpx.Client(
            timeout=self.settings.timeout_s,
            headers={"User-Agent": "cercanias-live-delays/0.1 (open-source research)"},
            follow_redirects=True,
        )
        self.stats = {f: FeedStats() for f in self.feeds}

    def _fetch(self, feed: str, retries: int = 3) -> bytes | None:
        url = self.settings.feed_url(feed)
        for attempt in range(retries):
            try:
                resp = self.client.get(url)
                resp.raise_for_status()
                return resp.content
            except httpx.HTTPError as exc:
                wait = 2**attempt
                log.warning("%s: %s (retry in %ss)", feed, exc, wait)
                time.sleep(wait)
        self.stats[feed].errors += 1
        return None

    def poll_once(self) -> int:
        """Fetch every feed once. Returns the number of new rows buffered."""
        new_rows = 0
        for feed in self.feeds:
            payload = self._fetch(feed)
            if payload is None:
                continue
            fetched_at = datetime.now(UTC)
            msg = decode(payload)
            ts = feed_timestamp(msg)
            st = self.stats[feed]
            st.fetched += 1
            if ts is not None and ts == self._last_ts.get(feed):
                st.unchanged += 1
                continue
            self._last_ts[feed] = ts
            rows = PARSERS[feed](msg, fetched_at)
            self.writer.add(feed, rows)
            st.rows += len(rows)
            new_rows += len(rows)
        return new_rows

    def run(self, duration_s: float | None = None) -> None:
        """Poll until stopped (SIGINT/SIGTERM) or ``duration_s`` elapses."""
        signal.signal(signal.SIGTERM, lambda *_: self.stop())
        start = last_flush = time.monotonic()
        try:
            while not self._stop:
                tick = time.monotonic()
                n = self.poll_once()
                log.info("poll: %d new rows, %d buffered", n, self.writer.pending())
                if tick - last_flush >= self.flush_every_s:
                    if self.writer.flush() and self.on_flush:
                        self.on_flush()
                    last_flush = tick
                if duration_s is not None and tick - start >= duration_s:
                    break
                time.sleep(max(0.0, self.settings.poll_interval_s - (time.monotonic() - tick)))
        except KeyboardInterrupt:
            log.info("interrupted")
        finally:
            paths = self.writer.flush()
            log.info("flushed %d files; stats=%s", len(paths), self.stats)

    def stop(self) -> None:
        self._stop = True
