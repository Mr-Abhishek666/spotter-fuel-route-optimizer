"""Road routing. ``RoutingProvider`` is the seam for replacing OSRM with another service."""
import logging
from dataclasses import dataclass
from typing import Protocol

import requests
from django.conf import settings
from django.core.cache import cache

from fuel_optimizer.exceptions import ProviderError, ProviderTimeout, RouteNotFound
from fuel_optimizer.services.geo import METERS_PER_MILE, is_within_us_bounds

logger = logging.getLogger(__name__)

Point = tuple[float, float]  # latitude, longitude


@dataclass(frozen=True)
class Route:
    provider: str
    distance_meters: float
    duration_seconds: float
    # GeoJSON order: (longitude, latitude)
    coordinates: tuple[tuple[float, float], ...]

    @property
    def distance_miles(self) -> float:
        return self.distance_meters / METERS_PER_MILE

    @property
    def duration_minutes(self) -> float:
        return self.duration_seconds / 60


class RoutingProvider(Protocol):
    name: str

    def fetch_route(self, start: Point, destination: Point) -> Route:
        """Return the fastest road route or raise a ServiceError."""


class OSRMProvider:
    """OSRM HTTP API v1. One request returns distance, duration and full geometry."""

    name = "OSRM"

    def fetch_route(self, start: Point, destination: Point) -> Route:
        # OSRM expects longitude,latitude.
        points = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in (start, destination))
        url = f"{settings.OSRM_BASE_URL}/route/v1/driving/{points}"
        try:
            response = requests.get(
                url,
                params={"overview": "full", "geometries": "geojson", "steps": "false"},
                headers={"User-Agent": settings.HTTP_USER_AGENT},
                timeout=settings.OSRM_TIMEOUT_SECONDS,
            )
        except requests.Timeout as exc:
            raise ProviderTimeout("The routing service did not respond in time.") from exc
        except requests.RequestException as exc:
            logger.warning("OSRM request failed: %s", exc)
            raise ProviderError("The routing service is currently unavailable.") from exc
        return self._parse(response)

    def _parse(self, response: requests.Response) -> Route:
        try:
            body = response.json()
        except ValueError as exc:
            if not response.ok:
                raise ProviderError(
                    "The routing service is currently unavailable.",
                    {"provider_status": response.status_code},
                ) from exc
            raise ProviderError("The routing service returned an unexpected response.") from exc

        # OSRM reports "no route" as HTTP 400 with a code, so look at the code first.
        code = body.get("code") if isinstance(body, dict) else None
        if code in ("NoRoute", "NoSegment"):
            raise RouteNotFound("No drivable road route connects these locations.")
        if not response.ok or code != "Ok":
            raise ProviderError(
                "The routing service rejected the request.",
                {"provider_status": response.status_code, "provider_code": code},
            )
        try:
            route = body["routes"][0]
            geometry = route["geometry"]
            coordinates = tuple((float(lon), float(lat)) for lon, lat in geometry["coordinates"])
            distance, duration = float(route["distance"]), float(route["duration"])
            valid = geometry["type"] == "LineString" and len(coordinates) >= 2
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError("The routing service returned an unexpected response.") from exc
        if not valid or distance < 0 or duration < 0:
            raise ProviderError("The routing service returned an unexpected response.")
        return Route(self.name, distance, duration, coordinates)


class RoutingService:
    """Validates input, reuses recent routes and counts real provider calls."""

    def __init__(self, provider: RoutingProvider | None = None):
        self.provider = provider or OSRMProvider()
        self.external_calls = 0

    def get_route(self, start: Point, destination: Point) -> Route:
        for point in (start, destination):
            if not is_within_us_bounds(*point):
                raise RouteNotFound("Route endpoints must be valid coordinates in the USA.")
        # Five decimals is about one metre.
        numbers = "_".join(f"{value:.5f}" for value in (*start, *destination))
        key = f"route:{self.provider.name}:{numbers}"
        route = cache.get(key)
        if route is None:
            self.external_calls += 1
            route = self.provider.fetch_route(start, destination)
            cache.set(key, route, settings.ROUTE_CACHE_SECONDS)
        return route
