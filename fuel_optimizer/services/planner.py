"""Coordinates one request: geocode, route, find stations, optimize, describe the result."""
import logging
import time
from decimal import Decimal

from django.conf import settings

from fuel_optimizer.exceptions import NoFeasibleFuelPlan, SameLocation, StationDataMissing
from fuel_optimizer.models import FuelStation
from fuel_optimizer.services import optimizer
from fuel_optimizer.services.geo import haversine_miles
from fuel_optimizer.services.geocoding import GeocodingService, Place
from fuel_optimizer.services.route_processor import Candidate, build_route_line, find_candidates
from fuel_optimizer.services.routing import RoutingService

logger = logging.getLogger(__name__)

CURRENCY = "USD"
ATTRIBUTION = (
    "Routing: Project OSRM. Map data and geocoding: © OpenStreetMap contributors (ODbL). "
    "Town reference points and street geocoding: US Census Bureau."
)


def assumptions() -> list[str]:
    tank = settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG
    return [
        f"The vehicle starts with a full {tank:g}-gallon tank, which is not charged.",
        "Partial refuelling is allowed and the tank does not have to be full on arrival.",
        "Only fuel bought during the trip counts towards the total cost. Each stop is rounded to "
        "the cent and the total is the sum of the stops.",
        "No safety reserve is kept, so a plan may reach a cheaper station or the destination with "
        "an empty tank.",
        f"Stations within {settings.ROUTE_CORRIDOR_MILES:g} miles of the route are considered. "
        f"The drive to a station and back is estimated as its straight-line distance times "
        f"{settings.DETOUR_ROAD_FACTOR:g} each way, and its fuel is included.",
        "Prices come from the supplied file, not from live data. When the file lists several "
        "prices for a station, the lower median is used.",
        "Stations with coordinate_precision 'city' are placed at their town's reference point, "
        "so their position, and the distance to them, is approximate and not the pump location.",
        "Duration is driving time on the route and excludes detours and time at the pump.",
    ]


def _rounded(value: float, places: int = 2) -> float:
    return round(float(value), places)


class RoutePlanner:
    def __init__(
        self,
        geocoder: GeocodingService | None = None,
        router: RoutingService | None = None,
    ):
        self.geocoder = geocoder or GeocodingService()
        self.router = router or RoutingService()

    def plan(self, start: str, destination: str) -> dict:
        """Return the complete API payload or raise a ServiceError."""
        started = time.perf_counter()
        origin = self.geocoder.resolve(start)
        target = self.geocoder.resolve(destination)
        ends = (origin.latitude, origin.longitude), (target.latitude, target.longitude)
        if haversine_miles(*ends[0], *ends[1]) < 0.1:
            raise SameLocation("Start and destination are the same place.")

        route = self.router.get_route(*ends)
        local_started = time.perf_counter()
        line = build_route_line(route, settings.ROUTE_SIMPLIFY_METERS)
        candidates = find_candidates(line, settings.ROUTE_CORRIDOR_MILES)
        distance = Decimal(str(round(route.distance_miles, 3)))
        plan = self._optimize(distance, candidates)
        finished = time.perf_counter()

        logger.info(
            "Planned %.0f miles: %d candidates, %d stops, %.0f ms local, %.0f ms total",
            distance, len(candidates), len(plan.purchases),
            (finished - local_started) * 1000, (finished - started) * 1000,
        )
        tank = settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG
        route_gallons = (distance / settings.VEHICLE_MPG).quantize(optimizer.GALLON_PLACES)
        return {
            "success": True,
            "start": self._place(origin),
            "destination": self._place(target),
            "route": {
                "distance_miles": _rounded(distance),
                "duration_minutes": _rounded(route.duration_minutes, 1),
                "geometry": line.as_geojson(),
            },
            "vehicle": {
                "max_range_miles": settings.VEHICLE_RANGE_MILES,
                "miles_per_gallon": settings.VEHICLE_MPG,
                "tank_capacity_gallons": tank,
                "initial_fuel_gallons": tank,
            },
            "fuel_summary": {
                "total_gallons_consumed": plan.gallons_consumed,
                "route_gallons": route_gallons,
                "detour_gallons": plan.gallons_consumed - route_gallons,
                "total_gallons_purchased": plan.gallons_purchased,
                "gallons_remaining_at_destination": plan.gallons_remaining,
                "total_fuel_cost": plan.total_cost,
                "currency": CURRENCY,
                "number_of_stops": len(plan.purchases),
            },
            "fuel_stops": [
                self._stop(number, purchase, candidates[purchase.index])
                for number, purchase in enumerate(plan.purchases, start=1)
            ],
            "final_leg": {
                "distance_miles": _rounded(plan.final_leg_miles),
                "remaining_range_miles": _rounded(plan.final_range_miles),
            },
            "assumptions": assumptions(),
            "meta": {
                "routing_provider": route.provider,
                "external_routing_api_calls": self.router.external_calls,
                "route_from_cache": self.router.external_calls == 0,
                "external_geocoding_api_calls": self.geocoder.external_calls,
                "candidate_stations": len(candidates),
                "local_processing_ms": _rounded((finished - local_started) * 1000, 1),
                "total_processing_ms": _rounded((finished - started) * 1000, 1),
                "attribution": ATTRIBUTION,
            },
        }

    @staticmethod
    def _optimize(distance: Decimal, candidates: list[Candidate]) -> optimizer.FuelPlan:
        factor = settings.DETOUR_ROAD_FACTOR
        stops = [
            optimizer.Stop(
                route_mile=Decimal(str(round(c.route_mile, 3))),
                price=c.station["retail_price"],
                access_miles=Decimal(str(round(c.offset_miles * factor, 3))),
            )
            for c in candidates
        ]
        try:
            return optimizer.optimize(
                distance, stops, settings.VEHICLE_RANGE_MILES, settings.VEHICLE_MPG
            )
        except optimizer.InfeasibleRoute as exc:
            if not FuelStation.objects.filter(geocode_status="resolved").exists():
                raise StationDataMissing(
                    "Fuel station data has not been loaded. Run import_fuel_stations and "
                    "geocode_fuel_stations."
                ) from exc
            raise NoFeasibleFuelPlan(
                f"The route cannot be completed with a {settings.VEHICLE_RANGE_MILES:g}-mile "
                "range because known fuel stations are too far apart.",
                {
                    "last_reachable_mile": float(exc.reachable_mile),
                    "next_station_or_destination_mile": float(exc.next_mile),
                    "route_distance_miles": _rounded(distance),
                },
            ) from exc

    @staticmethod
    def _place(place: Place) -> dict:
        return {
            "query": place.query, "resolved_name": place.name, "state": place.state,
            "latitude": place.latitude, "longitude": place.longitude,
        }

    @staticmethod
    def _stop(number: int, purchase: optimizer.Purchase, candidate: Candidate) -> dict:
        station = candidate.station
        return {
            "stop_number": number,
            "station_id": station["opis_id"],
            "station_name": station["name"],
            "address": station["address"],
            "city": station["city"],
            "state": station["state"],
            "latitude": station["latitude"],
            "longitude": station["longitude"],
            "coordinate_precision": station["coordinate_precision"],
            "is_approximate_location": station["coordinate_precision"] == "city",
            "distance_from_start_miles": _rounded(candidate.route_mile),
            "distance_from_previous_stop_miles": _rounded(purchase.miles_from_previous),
            "distance_from_route_miles": _rounded(candidate.offset_miles),
            "detour_miles_each_way": _rounded(candidate.offset_miles * settings.DETOUR_ROAD_FACTOR),
            "price_per_gallon": station["retail_price"],
            "gallons_purchased": purchase.gallons,
            "cost": purchase.cost,
            "range_on_arrival_miles": _rounded(purchase.arrival_range_miles),
            "remaining_range_miles": _rounded(purchase.departure_range_miles),
        }
