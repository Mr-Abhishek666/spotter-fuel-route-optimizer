"""Find stations near a route and place them along it.

Steps, cheapest filter first:

1. Simplify the provider's geometry (Douglas-Peucker). A coast-to-coast route shrinks
   from tens of thousands of points to a few thousand with a bounded error.
2. Ask the database for stations inside the route's bounding box (indexed).
3. Keep stations whose grid cell the route passes through or next to.
4. Project what is left onto the line with NumPy and apply the exact corridor limit.
"""
import math
from dataclasses import dataclass

import numpy as np

from fuel_optimizer.models import FuelStation
from fuel_optimizer.services.geo import METERS_PER_MILE, MILES_PER_DEGREE_LAT
from fuel_optimizer.services.routing import Route

STATION_FIELDS = (
    "opis_id", "name", "address", "city", "state", "latitude", "longitude",
    "retail_price", "coordinate_precision",
)
PROJECTION_CHUNK = 256  # stations per NumPy batch, bounds peak memory


@dataclass(frozen=True)
class RouteLine:
    """Simplified route. ``miles[i]`` is the road distance from the start to vertex i."""

    lat: np.ndarray
    lon: np.ndarray
    miles: np.ndarray

    def as_geojson(self) -> dict:
        points = np.column_stack((self.lon, self.lat)).round(6).tolist()
        return {"type": "LineString", "coordinates": points}


@dataclass(frozen=True)
class Candidate:
    station: dict
    route_mile: float
    offset_miles: float


def simplify(x: np.ndarray, y: np.ndarray, tolerance: float) -> np.ndarray:
    """Iterative Douglas-Peucker. Returns the indexes of the points to keep."""
    keep = np.zeros(len(x), dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, len(x) - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        dx, dy = x[last] - x[first], y[last] - y[first]
        px, py = x[first + 1:last] - x[first], y[first + 1:last] - y[first]
        length_sq = dx * dx + dy * dy
        t = np.clip((px * dx + py * dy) / length_sq, 0, 1) if length_sq else 0.0
        distance_sq = (px - t * dx) ** 2 + (py - t * dy) ** 2
        worst = int(distance_sq.argmax())
        if distance_sq[worst] > tolerance * tolerance:
            middle = first + 1 + worst
            keep[middle] = True
            stack += [(first, middle), (middle, last)]
    return np.flatnonzero(keep)


def build_route_line(route: Route, tolerance_meters: float) -> RouteLine:
    """Simplify the geometry while keeping true along-road distances at each vertex."""
    lon, lat = np.array(route.coordinates, dtype=float).T
    mid_lat = np.radians((lat[1:] + lat[:-1]) / 2)
    steps = MILES_PER_DEGREE_LAT * np.hypot(np.diff(lat), np.diff(lon) * np.cos(mid_lat))
    miles = np.concatenate(([0.0], np.cumsum(steps)))
    if miles[-1] > 0:
        # The provider's distance is authoritative. Spread the small difference evenly.
        miles *= route.distance_miles / miles[-1]
    scale = math.cos(math.radians(float(lat.mean())))
    kept = simplify(
        lon * scale * MILES_PER_DEGREE_LAT, lat * MILES_PER_DEGREE_LAT,
        tolerance_meters / METERS_PER_MILE,
    )
    return RouteLine(lat[kept], lon[kept], miles[kept])


def _cells_near_line(line: RouteLine, cell: float) -> set[tuple[int, int]]:
    """Grid cells the line touches, plus their neighbours."""
    cells: set[tuple[int, int]] = set()
    lengths = np.maximum(np.abs(np.diff(line.lat)), np.abs(np.diff(line.lon)))
    for i, length in enumerate(lengths):
        # Sample each segment at least twice per cell so that none is skipped.
        t = np.linspace(0, 1, int(length / cell * 2) + 2)
        rows = np.floor((line.lat[i] + t * (line.lat[i + 1] - line.lat[i])) / cell).astype(int)
        cols = np.floor((line.lon[i] + t * (line.lon[i + 1] - line.lon[i])) / cell).astype(int)
        cells.update(zip(rows.tolist(), cols.tolist()))
    return {(r + dr, c + dc) for r, c in cells for dr in (-1, 0, 1) for dc in (-1, 0, 1)}


def project(line: RouteLine, lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Nearest point of the line for each station: (route mile, straight-line offset).

    Coordinates are flattened around each station, which is accurate to well under one
    percent at corridor scale.
    """
    route_miles, offsets = np.empty(len(lat)), np.empty(len(lat))
    for start in range(0, len(lat), PROJECTION_CHUNK):
        part = slice(start, start + PROJECTION_CHUNK)
        scale = MILES_PER_DEGREE_LAT * np.cos(np.radians(lat[part]))[:, None]
        # Line vertices relative to each station, which sits at the origin.
        x = (line.lon[None, :] - lon[part][:, None]) * scale
        y = (line.lat[None, :] - lat[part][:, None]) * MILES_PER_DEGREE_LAT
        dx, dy = np.diff(x, axis=1), np.diff(y, axis=1)
        length_sq = dx * dx + dy * dy
        with np.errstate(divide="ignore", invalid="ignore"):
            t = -(x[:, :-1] * dx + y[:, :-1] * dy) / length_sq
        t = np.clip(np.where(length_sq > 0, t, 0.0), 0, 1)
        distance = np.hypot(x[:, :-1] + t * dx, y[:, :-1] + t * dy)
        best = distance.argmin(axis=1)
        rows = np.arange(len(best))
        offsets[part] = distance[rows, best]
        segment = line.miles[best + 1] - line.miles[best]
        route_miles[part] = line.miles[best] + t[rows, best] * segment
    return route_miles, offsets


def find_candidates(line: RouteLine, corridor_miles: float) -> list[Candidate]:
    """Stations within ``corridor_miles`` of the route, ordered along it. One query."""
    lat_margin = corridor_miles / MILES_PER_DEGREE_LAT
    widest = math.cos(math.radians(min(80.0, float(np.abs(line.lat).max()) + lat_margin)))
    lon_margin = lat_margin / widest
    stations = list(
        FuelStation.objects.filter(
            geocode_status=FuelStation.GeocodeStatus.RESOLVED,
            latitude__range=(float(line.lat.min()) - lat_margin,
                             float(line.lat.max()) + lat_margin),
            longitude__range=(float(line.lon.min()) - lon_margin,
                              float(line.lon.max()) + lon_margin),
        ).order_by().values(*STATION_FIELDS)
    )
    # A cell at least as wide as the corridor makes the neighbour test lossless.
    cell = max(lon_margin, 0.1)
    near = _cells_near_line(line, cell)
    stations = [
        s for s in stations
        if (math.floor(float(s["latitude"]) / cell), math.floor(float(s["longitude"]) / cell))
        in near
    ]
    if not stations:
        return []
    route_miles, offsets = project(
        line,
        np.array([float(s["latitude"]) for s in stations]),
        np.array([float(s["longitude"]) for s in stations]),
    )
    candidates = [
        Candidate(station, float(mile), float(offset))
        for station, mile, offset in zip(stations, route_miles, offsets)
        if offset <= corridor_miles
    ]
    return sorted(candidates, key=lambda c: (c.route_mile, c.station["opis_id"]))
