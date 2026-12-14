"""Turn a user's start or destination text into US coordinates (OpenStreetMap Nominatim).

Successful answers are cached in the database, so a place is looked up only once.
"""
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass

import requests
from django.conf import settings

from fuel_optimizer.exceptions import (
    AmbiguousLocation,
    LocationNotFound,
    LocationOutsideUSA,
    ProviderError,
    ProviderTimeout,
)
from fuel_optimizer.models import GeocodeCache
from fuel_optimizer.services.geo import US_STATES, is_within_us_bounds

logger = logging.getLogger(__name__)

PROVIDER = "nominatim"
# A same-named town in another state is a real alternative when its importance is
# within this margin of the best match. "Houston" is clear, "Springfield" is not.
AMBIGUITY_MARGIN = 0.1

_STATE_CODES = {name.lower(): code for code, name in US_STATES.items()}
_STATE_CODES |= {code.lower(): code for code in US_STATES}
_COUNTRY_NAMES = {"usa", "us", "u.s.", "u.s.a.", "united states", "united states of america"}


@dataclass(frozen=True)
class Place:
    query: str
    name: str
    state: str
    latitude: float
    longitude: float


def normalize_query(text: str) -> str:
    """Cache key: lower case, single spaces, tidy commas, no trailing country name."""
    parts = [re.sub(r"\s+", " ", part).strip().lower() for part in text.split(",")]
    parts = [part for part in parts if part]
    while len(parts) > 1 and parts[-1] in _COUNTRY_NAMES:
        parts.pop()
    return ", ".join(parts)


def named_state(query: str) -> str | None:
    """State code if the last comma-separated part is a US state, with or without a ZIP."""
    if "," not in query:
        return None
    last = re.sub(r"\s*\b\d{5}(-\d{4})?$", "", query.rsplit(",", 1)[1]).strip()
    return _STATE_CODES.get(last)


class NominatimClient:
    """Minimal search client that respects the one-request-per-second usage policy."""

    _lock = threading.Lock()
    _last_request = 0.0

    def search(self, query: str, us_only: bool) -> list[dict]:
        params = {"q": query, "format": "jsonv2", "addressdetails": 1, "limit": 10,
                  "accept-language": "en"}
        if us_only:
            params["countrycodes"] = "us"
        self._wait_for_turn()
        try:
            response = requests.get(
                f"{settings.NOMINATIM_BASE_URL}/search", params=params,
                headers={"User-Agent": settings.HTTP_USER_AGENT},
                timeout=settings.NOMINATIM_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            results = response.json()
        except requests.Timeout as exc:
            raise ProviderTimeout("The geocoding service did not respond in time.") from exc
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Nominatim request failed: %s", exc)
            raise ProviderError("The geocoding service is currently unavailable.") from exc
        if not isinstance(results, list):
            raise ProviderError("The geocoding service returned an unexpected response.")
        return results

    @classmethod
    def _wait_for_turn(cls) -> None:
        with cls._lock:
            delay = cls._last_request + settings.NOMINATIM_MIN_INTERVAL_SECONDS - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            cls._last_request = time.monotonic()


class GeocodingService:
    def __init__(self, client: NominatimClient | None = None):
        self.client = client or NominatimClient()
        self.external_calls = 0

    def resolve(self, text: str) -> Place:
        """Return the US place for ``text`` or raise a ServiceError that says why not."""
        query = normalize_query(text)
        cached = GeocodeCache.objects.filter(query=query).first()
        if cached:
            return Place(**{**cached.payload, "query": text})

        state = named_state(query)
        # "Toronto, Ontario" must not be forced onto a US namesake, so a qualifier that
        # is not a US state is searched worldwide and the country is checked afterwards.
        us_only = state is not None or "," not in query or bool(re.search(r"\d{5}$", query))
        self.external_calls += 1
        results = self.client.search(query, us_only)
        if not results:
            raise LocationNotFound(f"No US location was found for '{text}'.", {"query": text})
        place = self._choose(text, results, state)
        GeocodeCache.objects.update_or_create(
            query=query, defaults={"provider": PROVIDER, "payload": asdict(place)}
        )
        return place

    def _choose(self, text: str, results: list[dict], state: str | None) -> Place:
        if self._state_of(results[0]) is None:
            raise LocationOutsideUSA(
                f"'{text}' is not in the 50 US states or Washington, DC.", {"query": text}
            )
        candidates = [(r, code) for r in results if (code := self._state_of(r))]
        if state:
            candidates = [(r, code) for r, code in candidates if code == state]
            if not candidates:
                raise LocationNotFound(
                    f"No location was found for '{text}' in {US_STATES[state]}.", {"query": text}
                )
        best, best_state = candidates[0]
        if not state:
            floor = self._importance(best) - AMBIGUITY_MARGIN
            options = {code: r for r, code in reversed(candidates)
                       if self._importance(r) >= floor}
            # A digit means a street address or ZIP, which is specific enough.
            if len(options) > 1 and not re.search(r"\d", text):
                names = [r["display_name"] for r, code in candidates if options.get(code) is r]
                raise AmbiguousLocation(
                    f"'{text}' matches places in several states. Add the state name.",
                    {"query": text, "candidates": names[:5]},
                )
        try:
            latitude, longitude = float(best["lat"]), float(best["lon"])
            name = str(best["display_name"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("The geocoding service returned an unexpected response.") from exc
        if not is_within_us_bounds(latitude, longitude):
            raise ProviderError("The geocoding service returned invalid coordinates.")
        return Place(text, name, best_state, latitude, longitude)

    @staticmethod
    def _importance(result: dict) -> float:
        return float(result.get("importance") or 0)

    @staticmethod
    def _state_of(result: dict) -> str | None:
        """Two-letter state code, or None when the result is not in the 50 states or DC."""
        address = result.get("address") or {}
        if address.get("country_code") != "us":
            return None
        code = str(address.get("ISO3166-2-lvl4", "")).removeprefix("US-")
        if code in US_STATES:
            return code
        return _STATE_CODES.get(str(address.get("state", "")).lower())
