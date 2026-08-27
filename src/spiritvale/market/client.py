"""Async client for the SpiritVale companion APIs.

There is **no official SpiritVale market API** (2026-08).  The community site
``spiritvalemarket.com`` is the practical source: it serves the full item catalog
itself and proxies live vending-stall listings from ``spiritvale.info``.  This
client wraps both, with the direct spiritvale.info Inertia call kept as a
fallback for when the proxy is unavailable.

Endpoints, as reverse-engineered from the site's own ``app.js``:

===========================================  ==================================
``GET /api/catalog``                          equipment / artifacts / cards /
                                              gems / consumables / materials
``GET /api/world``                            maps, monsters, drop tables
``GET /api/vending?filterType=&filterName=``  live stall listings (Inertia
                                              envelope; payload at
                                              ``props.vending.shops[]``)
``GET /api/price-history?item=&type=``        hourly (7d) + daily-low (30d) rows
``GET /api/leaderboards``                     boss-kill ranking
``GET /api/debug/health?debug=1``             upstream freshness / row counts
===========================================  ==================================
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Self

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

#: Catalog buckets, which double as the ``filterType`` values the vending API takes.
ITEM_KINDS: tuple[str, ...] = (
    "equipment",
    "artifacts",
    "cards",
    "gems",
    "consumables",
    "materials",
)

_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class UpstreamError(RuntimeError):
    """The upstream API failed or answered with something unusable."""


@dataclass(slots=True)
class Listing:
    """One vending-stall offer."""

    item_name: str
    kind: str
    price: int
    count: int
    refine: int
    shop: str = ""
    character_name: str = ""
    map_name: str = ""
    server: str = ""
    observed_at: datetime | None = None

    @classmethod
    def from_shop(cls, shop: dict[str, Any], *, kind: str, item_name: str) -> Listing | None:
        info = shop.get("itemInfo") or {}
        price = _as_int(info.get("price"))
        if price <= 0:
            return None
        return cls(
            item_name=str(shop.get("itemName") or info.get("name") or item_name or "").strip(),
            kind=kind,
            price=price,
            count=_as_int(info.get("count")),
            refine=_as_int(info.get("refine")),
            shop=str(shop.get("name") or ""),
            character_name=str(shop.get("characterName") or ""),
            map_name=str(shop.get("map") or ""),
            server=str(shop.get("server") or ""),
            observed_at=datetime.now(UTC),
        )


@dataclass(slots=True)
class PriceHistoryPoint:
    item_name: str
    kind: str
    period: str  # "hourly" | "daily"
    lowest_price: int
    listing_count: int
    sampled_at: datetime | None

    @classmethod
    def from_row(cls, row: dict[str, Any], *, item_name: str, kind: str, period: str):
        price = _as_int(row.get("lowestPrice", row.get("lowest_price")))
        if price <= 0:
            return None
        stamp = (
            row.get("sampledAt")
            or row.get("sampled_at")
            or row.get("sampleHour")
            or row.get("sample_hour")
        )
        return cls(
            item_name=item_name,
            kind=kind,
            period=period,
            lowest_price=price,
            listing_count=_as_int(row.get("listingCount", row.get("listing_count"))),
            sampled_at=_parse_timestamp(stamp),
        )


class SpiritValeClient:
    """Thin async wrapper with retries and a short in-process vending cache.

    Usage::

        async with SpiritValeClient() as client:
            catalog = await client.catalog()
            listings = await client.vending(kind="equipment")
    """

    def __init__(
        self,
        *,
        market_base_url: str | None = None,
        info_base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        retries: int | None = None,
        vending_cache_seconds: float = 45.0,
    ) -> None:
        settings = get_settings()
        self.market_base_url = (market_base_url or settings.market_base_url).rstrip("/")
        self.info_base_url = (info_base_url or settings.info_base_url).rstrip("/")
        self.retries = settings.http_retries if retries is None else retries
        self._timeout = settings.http_timeout if timeout is None else timeout
        self._vending_cache_seconds = vending_cache_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "application/json, text/plain, */*",
                "Referer": f"{self.market_base_url}/",
            },
        )
        self._vending_cache: dict[tuple[str, str], tuple[float, list[Listing]]] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # -- raw endpoints -----------------------------------------------------

    async def catalog(self) -> dict[str, list[dict[str, Any]]]:
        """Full item database, keyed by :data:`ITEM_KINDS`."""
        data = await self._get_json(f"{self.market_base_url}/api/catalog", cache="no-store")
        if not isinstance(data, dict):
            raise UpstreamError("catalog response was not a JSON object")
        return {kind: list(data.get(kind) or []) for kind in ITEM_KINDS}

    async def world(self) -> dict[str, Any]:
        """Maps, monsters and drop tables."""
        data = await self._get_json(f"{self.market_base_url}/api/world")
        if not isinstance(data, dict):
            raise UpstreamError("world response was not a JSON object")
        return data

    async def leaderboards(self) -> dict[str, Any]:
        data = await self._get_json(f"{self.market_base_url}/api/leaderboards")
        return data if isinstance(data, dict) else {}

    async def health(self) -> dict[str, Any]:
        """Upstream freshness: cache age, price-history row counts, source checks."""
        data = await self._get_json(f"{self.market_base_url}/api/debug/health", params={"debug": 1})
        return data if isinstance(data, dict) else {}

    # -- prices ------------------------------------------------------------

    async def vending(
        self,
        *,
        kind: str = "all",
        item_name: str = "",
        use_cache: bool = True,
    ) -> list[Listing]:
        """Live stall listings.

        ``kind="all"`` with an empty ``item_name`` sweeps every category in one
        request, which is how the price poller stays cheap.  An empty result is
        normal and not an error — SpiritVale's stall feed goes quiet whenever the
        upstream scraper has nothing (it has been empty since the trading rebuild).
        """
        key = (kind, item_name.strip().lower())
        if use_cache:
            cached = self._vending_cache.get(key)
            if cached and (asyncio.get_running_loop().time() - cached[0]) < self._vending_cache_seconds:
                return cached[1]

        params: dict[str, str] = {}
        if kind and kind != "all":
            params["filterType"] = kind
        if item_name:
            params["filterName"] = item_name

        try:
            payload = await self._get_json(f"{self.market_base_url}/api/vending", params=params)
            vending = _unwrap_inertia_vending(payload)
        except UpstreamError:
            log.warning("vending proxy failed, falling back to spiritvale.info", exc_info=True)
            vending = await self._vending_direct(params)

        listings = [
            listing
            for shop in (vending.get("shops") or [])
            if (listing := Listing.from_shop(shop, kind=kind, item_name=item_name)) is not None
        ]
        if use_cache:
            self._vending_cache[key] = (asyncio.get_running_loop().time(), listings)
        return listings

    async def price_history(self, item_name: str, kind: str) -> list[PriceHistoryPoint]:
        """Hourly samples (last 7d) plus daily lows (last 30d) for one item."""
        data = await self._get_json(
            f"{self.market_base_url}/api/price-history",
            params={"item": item_name, "type": kind},
        )
        if not isinstance(data, dict):
            return []
        points: list[PriceHistoryPoint] = []
        for period, rows in (("hourly", data.get("rows")), ("daily", data.get("dailyRows"))):
            for row in rows or []:
                point = PriceHistoryPoint.from_row(row, item_name=item_name, kind=kind, period=period)
                if point is not None:
                    points.append(point)
        return points

    async def _vending_direct(self, params: dict[str, str]) -> dict[str, Any]:
        """Bypass the proxy and ask spiritvale.info's Inertia endpoint directly.

        ``vending`` is a *deferred* Inertia prop, so the partial-reload headers
        are required or the payload comes back without it.
        """
        response = await self._request(
            "GET",
            f"{self.info_base_url}/game/vending",
            params=params,
            headers={
                "X-Inertia": "true",
                "X-Inertia-Partial-Component": "game/VendingPage",
                "X-Inertia-Partial-Data": "vending",
                "Accept": "text/html, application/xhtml+xml",
            },
        )
        try:
            return _unwrap_inertia_vending(response.json())
        except ValueError as exc:
            raise UpstreamError("spiritvale.info returned non-JSON") from exc

    # -- plumbing ----------------------------------------------------------

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        cache: str | None = None,
    ) -> Any:
        headers = {"Cache-Control": cache} if cache else None
        response = await self._request("GET", url, params=params, headers=headers)
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamError(f"{url} returned non-JSON ({response.status_code})") from exc

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(1, max(1, self.retries) + 1):
            try:
                response = await self._client.request(method, url, params=params, headers=headers)
                if response.status_code in _RETRYABLE_STATUS:
                    raise UpstreamError(f"{url} -> HTTP {response.status_code}")
                response.raise_for_status()
                return response
            except (httpx.HTTPError, UpstreamError) as exc:
                last_error = exc
                if attempt >= max(1, self.retries):
                    break
                delay = min(8.0, 0.5 * 2 ** (attempt - 1)) * (1.0 + random.random() * 0.25)
                log.debug("retry %s/%s for %s in %.1fs (%s)", attempt, self.retries, url, delay, exc)
                await asyncio.sleep(delay)
        raise UpstreamError(f"request to {url} failed after {self.retries} attempts") from last_error


def _unwrap_inertia_vending(payload: Any) -> dict[str, Any]:
    """Pull ``props.vending`` out of an Inertia envelope.

    The upstream is inconsistent: ``vending`` is an object with ``shops`` when
    there is data and a bare ``[]`` when there is not, so both shapes are folded
    into a dict here.
    """
    if not isinstance(payload, dict):
        raise UpstreamError("vending response was not a JSON object")
    vending = payload.get("props", {}).get("vending", payload.get("vending"))
    if isinstance(vending, dict):
        return vending
    if isinstance(vending, list):
        return {"shops": vending}
    return {"shops": []}


def _as_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    for candidate in (text, text.replace(" ", "T")):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None
