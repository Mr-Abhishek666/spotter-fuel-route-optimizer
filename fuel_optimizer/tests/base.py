"""Shared test helpers. Tests run on MariaDB and can never reach the network."""
import json
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase

from fuel_optimizer.models import FuelStation


class OfflineTestCase(TestCase):
    """Fails loudly if code under test tries to make a real HTTP request."""

    def setUp(self):
        super().setUp()
        cache.clear()  # routes and rate-limit counters
        blocker = mock.patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("A test tried to use the network"),
        )
        self.http = blocker.start()
        self.addCleanup(blocker.stop)
        # No reason to wait for Nominatim's rate limit when nothing is sent.
        sleeper = mock.patch(
            "fuel_optimizer.services.geocoding.NominatimClient._wait_for_turn"
        )
        sleeper.start()
        self.addCleanup(sleeper.stop)


def http_response(body, status: int = 200) -> requests.Response:
    """A real ``requests.Response`` carrying ``body`` (JSON-encoded unless it is text)."""
    response = requests.Response()
    response.status_code = status
    response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    return response


def make_station(opis_id: int, lat=None, lon=None, price="3.50", **extra) -> FuelStation:
    """Create a test-only station. These never exist outside the test database."""
    fields = {
        "name": f"TEST STOP {opis_id}", "address": "I-1, EXIT 1", "city": "Testville",
        "state": "TX", "rack_id": 1, "retail_price": price, "price_min": price,
        "price_max": price, "latitude": lat, "longitude": lon,
        "geocode_status": "resolved" if lat is not None else "pending",
        "coordinate_precision": "exit" if lat is not None else "",
    }
    return FuelStation.objects.create(opis_id=opis_id, **{**fields, **extra})


def nominatim_result(name="Houston, Harris County, Texas, United States", lat="29.7589382",
                     lon="-95.3676974", state="TX", country="us", importance=0.7) -> dict:
    return {"display_name": name, "lat": lat, "lon": lon, "importance": importance,
            "address": {"country_code": country, "ISO3166-2-lvl4": f"{country.upper()}-{state}"}}


def osrm_body(coordinates, miles: float, seconds: float = 3600) -> dict:
    return {"code": "Ok", "routes": [{
        "distance": miles * 1609.344, "duration": seconds,
        "geometry": {"type": "LineString", "coordinates": coordinates},
    }]}
