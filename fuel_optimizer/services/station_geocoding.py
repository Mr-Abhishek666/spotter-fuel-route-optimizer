"""Offline resolution of truck-stop coordinates.

The price file has no coordinates and almost no street addresses. Most addresses
name a highway exit ("I-44, EXIT 283 & US-69") or a pair of roads, so stations are
resolved from the most exact method that gives a trustworthy answer:

1. exit    The exit number, highway and state are matched against OpenStreetMap
           `motorway_junction` nodes. This needs an Overpass server of your own or files
           already in data/cache, because the public servers are not for automated jobs.
2. street  Street addresses and surface-road intersections go through the US Census
           batch geocoder. Exit addresses are never sent there because it reads
           "EXIT 50 & US-31" as house number 50 on US-31.
3. city    The Census Gazetteer reference point of the station's town. It is
           approximate and is always labelled as such.

Every exact match must lie near the named town, otherwise it is discarded. A station
that no method can place keeps NULL coordinates and is reported as unresolved. No
coordinate is ever guessed.
"""
import csv
import io
import json
import logging
import re
import time
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import requests
from django.conf import settings

from fuel_optimizer.models import FuelStation
from fuel_optimizer.services.geo import haversine_miles, is_within_us_bounds

logger = logging.getLogger(__name__)

Point = tuple[float, float]  # latitude, longitude
Precision = FuelStation.Precision
Status = FuelStation.GeocodeStatus

# An exact match farther than this from its town is treated as a wrong match.
MAX_MILES_FROM_CITY = 25.0
# Nodes of one interchange (both carriageways, A/B ramps) lie within this distance.
MAX_INTERCHANGE_SPREAD_MILES = 4.0
CENSUS_BATCH_SIZE = 1000

SOURCE_EXIT = "OpenStreetMap"
SOURCE_STREET = "US Census Geocoder"
SOURCE_CITY = "US Census Gazetteer"
SOURCE_CITY_OSM = "OpenStreetMap Nominatim"


@dataclass(frozen=True)
class Match:
    point: Point
    precision: str
    source: str
    note: str = ""


def _session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = settings.HTTP_USER_AGENT
    return session


# --- Address parsing ------------------------------------------------------------

_HIGHWAY = re.compile(
    r"\b(I|[A-Z]{2}|HWY|LOOP|RTE|ROUTE)(?:\s*HWY)?[\s-]*(\d+)([NSEW]\b)?", re.I
)
_EXIT = re.compile(r"EXITS?[\s,#-]*(\d+)\s*-?\s*([A-Z])?(?![A-Z0-9])", re.I)


def parse_highways(text: str) -> set[str]:
    """Return comparable highway names, for example {"I35W", "US69", "51"}.

    State and local routes keep only their number, because OpenStreetMap tags them
    with a state prefix ("OK 51") and the price file uses "SR-51", "ST 51" or "HWY 51".
    """
    names = set()
    for kind, number, suffix in _HIGHWAY.findall(text):
        kind = kind.upper()
        prefix = kind if kind in ("I", "US") else ""
        # Only split interstates (I-35E/W) use the letter as part of the name.
        names.add(f"{prefix}{int(number)}{suffix.upper() if kind == 'I' else ''}")
    return names


def parse_osm_refs(ref: str) -> set[str]:
    """Normalize an OSM way ref such as "I 44;US 277;OK 51" the same way."""
    names = set()
    for part in ref.split(";"):
        match = re.match(r"\s*([A-Za-z]+)?[\s-]*(\d+)\s*([NSEW])?\b", part)
        if match:
            kind = (match[1] or "").upper()
            prefix = kind if kind in ("I", "US") else ""
            names.add(f"{prefix}{int(match[2])}{(match[3] or '').upper() if kind == 'I' else ''}")
    return names


def parse_exit(address: str) -> tuple[set[str], int, str] | None:
    """Split "I-75, EXIT 144-B" into ({"I75"}, 144, "B"), or None without an exit."""
    match = _EXIT.search(address)
    if not match:
        return None
    # Roads before the word EXIT carry the exit number, those after it are cross streets.
    highways = parse_highways(address[: match.start()]) or parse_highways(address[match.end():])
    if not highways:
        return None
    return highways, int(match[1]), (match[2] or "").upper()


# --- Town reference points ------------------------------------------------------

_PLACE_SUFFIX = re.compile(
    r"\s+(CDP|CCD|city|town|village|borough|charter township|township|municipality|UT|plantation)$"
)
_ABBREVIATIONS = {"st": "saint", "ste": "sainte", "ft": "fort", "mt": "mount", "s": "south",
                  "n": "north", "e": "east", "w": "west"}


def normalize_city(name: str) -> str:
    """Make "St. Louis", "Saint Louis" and "ST LOUIS" (or "Mc Lean", "McLean") comparable."""
    name = re.sub(r"\s*\(.*?\)", "", name.lower())
    name = re.sub(r"[.'`,]", "", name).replace("-", " ").replace("/", " ")
    words = [_ABBREVIATIONS.get(word, word) for word in name.split()]
    text = " ".join(words)
    # Spacing varies ("De Forest"/"DeForest", "La Salle"/"LaSalle"), so drop it.
    return text.replace(" ", "")


class CityIndex:
    """Looks up town reference points by (state, normalized name)."""

    FILES = (("place", "2025_Gaz_place_national.zip"), ("cousub", "2025_Gaz_cousubs_national.zip"))

    def __init__(self, points: dict[tuple[str, str], list[Point]]):
        self._points = points

    @classmethod
    def load(cls, session: requests.Session) -> "CityIndex":
        """Incorporated places and CDPs first, county subdivisions only as a backup."""
        points: dict[tuple[str, str], list[Point]] = {}
        for _, filename in cls.FILES:
            frame = cls._read(session, filename)
            level: dict[tuple[str, str], list[Point]] = defaultdict(list)
            rows = zip(frame["USPS"], frame["NAME"], frame["INTPTLAT"], frame["INTPTLONG"])
            for state, name, latitude, longitude in rows:
                name = _PLACE_SUFFIX.sub("", re.sub(r"\s*\(balance\)$", "", name))
                point = (float(latitude), float(longitude))
                if point not in level[state, normalize_city(name)]:
                    level[state, normalize_city(name)].append(point)
            for key, values in level.items():
                points.setdefault(key, values)
        return cls(points)

    @staticmethod
    def _read(session: requests.Session, filename: str) -> pd.DataFrame:
        path = settings.GEODATA_CACHE_DIR / filename
        if not path.exists():
            logger.info("Downloading %s", filename)
            response = session.get(f"{settings.CENSUS_GAZETTEER_URL}/{filename}", timeout=120)
            response.raise_for_status()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(response.content)
        with zipfile.ZipFile(path) as archive:
            raw = archive.read(archive.namelist()[0])
        frame = pd.read_csv(io.BytesIO(raw), sep="|", dtype=str, encoding="utf-8-sig")
        frame.columns = [column.strip() for column in frame.columns]
        return frame

    def find(self, state: str, city: str) -> list[Point]:
        """Every town with that name in the state. More than one means ambiguous."""
        return self._points.get((state, normalize_city(city)), [])


# --- Highway exits --------------------------------------------------------------


@dataclass(frozen=True)
class ExitNode:
    point: Point
    number: int
    letters: frozenset[str]
    highways: frozenset[str]


class ExitIndex:
    """OpenStreetMap highway exits of one state, grouped by exit number."""

    QUERY = """[out:json][timeout:170];
area["ISO3166-2"="US-{state}"]["admin_level"="4"]->.a;
node(area.a)["highway"="motorway_junction"]["ref"]->.j;
.j out body qt;
way(bn.j)["highway"~"^(motorway|trunk|primary)$"]["ref"];
out body qt;"""

    def __init__(self, elements: Iterable[dict]):
        elements = list(elements)
        highways: dict[int, set[str]] = defaultdict(set)
        for way in elements:
            if way["type"] == "way":
                names = parse_osm_refs(way["tags"].get("ref", ""))
                for node_id in way["nodes"]:
                    highways[node_id] |= names
        self._by_number: dict[int, list[ExitNode]] = defaultdict(list)
        for node in elements:
            if node["type"] != "node":
                continue
            # Refs look like "283", "171B", "171A-B" or "12;13".
            for number, letters in re.findall(r"(\d+)\s*((?:-?[A-Za-z]\b|[A-Za-z](?=-))*)",
                                              node["tags"].get("ref", "")):
                self._by_number[int(number)].append(ExitNode(
                    (node["lat"], node["lon"]), int(number),
                    frozenset(re.findall(r"[A-Z]", letters.upper())),
                    frozenset(highways[node["id"]]),
                ))

    @classmethod
    def load(cls, session: requests.Session, state: str) -> "ExitIndex":
        path = settings.GEODATA_CACHE_DIR / "overpass" / f"US-{state}.json"
        if not path.exists():
            elements = cls._download(session, state)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(elements), encoding="utf-8")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def _download(cls, session: requests.Session, state: str) -> list[dict]:
        if not settings.OVERPASS_URLS:
            raise ConnectionError(f"No exit data for {state}: OVERPASS_URLS is not configured")
        error: Exception | None = None
        for attempt in range(6):
            url = settings.OVERPASS_URLS[attempt % len(settings.OVERPASS_URLS)]
            try:
                response = session.post(
                    url, data={"data": cls.QUERY.format(state=state)}, timeout=200
                )
                response.raise_for_status()
                body = response.json()
                # A server-side timeout still answers 200 with a remark and partial data.
                if body.get("remark"):
                    raise ValueError(body["remark"])
                if not body["elements"]:
                    raise ValueError("no exits returned")
                keep = ("type", "id", "lat", "lon", "nodes")
                return [
                    {**{k: e[k] for k in keep if k in e}, "tags": {"ref": e["tags"]["ref"]}}
                    for e in body["elements"]
                ]
            except (requests.RequestException, ValueError, KeyError) as exc:
                error = exc
                logger.warning("Overpass %s attempt %s: %s", state, attempt + 1, str(exc)[:150])
                time.sleep(10 * (attempt + 1))
        raise ConnectionError(f"Overpass download for {state} failed: {error}")

    def find(self, address: str, towns: list[Point]) -> tuple[Match | None, str]:
        """Return the matching interchange, or the reason there is none."""
        parsed = parse_exit(address)
        if parsed is None:
            return None, "no exit number in address"
        highways, number, letter = parsed
        nodes = [node for node in self._by_number[number] if node.highways & highways]
        if letter:
            nodes = [node for node in nodes if letter in node.letters] or nodes
        if not nodes:
            return None, f"exit {number} not found in OpenStreetMap"
        if towns:
            def distance(node: ExitNode) -> float:
                return min(haversine_miles(*node.point, *town) for town in towns)

            nodes = [node for node in nodes if distance(node) <= MAX_MILES_FROM_CITY]
            if not nodes:
                return None, f"exit {number} is not near the named town"
            nearest = min(nodes, key=distance)
            nodes = [node for node in nodes
                     if haversine_miles(*node.point, *nearest.point)
                     <= MAX_INTERCHANGE_SPREAD_MILES]
        if any(haversine_miles(*nodes[0].point, *node.point) > MAX_INTERCHANGE_SPREAD_MILES
               for node in nodes):
            return None, f"exit {number} matches several places"
        # Use the real node closest to the middle of the interchange.
        latitude = sum(node.point[0] for node in nodes) / len(nodes)
        longitude = sum(node.point[1] for node in nodes) / len(nodes)
        best = min(nodes, key=lambda node: haversine_miles(*node.point, latitude, longitude))
        return Match(best.point, Precision.EXIT, SOURCE_EXIT, f"exit {number}{letter}"), ""


# --- Census batch geocoder --------------------------------------------------------


def census_query(address: str) -> str | None:
    """Return the text worth sending to the Census geocoder, or None.

    Only real street addresses and intersections of two surface roads qualify.
    """
    address = re.sub(r"\s+", " ", address).strip()
    if _EXIT.search(address) or "EXIT" in address.upper():
        return None
    if re.match(r"^\d+\s+\S+", address):
        return address
    roads = [road.strip() for road in re.split(r"\s*[&/]\s*", address) if road.strip()]
    roads = [road for road in roads if not re.match(r"^I-?\s?\d", road, re.I)]
    return f"{roads[0]} & {roads[1]}" if len(roads) >= 2 else None


def census_batch(
    session: requests.Session, rows: list[tuple[int, str, str, str]]
) -> dict[int, tuple[Point, str]]:
    """Send one batch of (id, street, city, state). Returns {id: (point, matched address)}."""
    buffer = io.StringIO()
    csv.writer(buffer).writerows((*row, "") for row in rows)
    response = session.post(
        settings.CENSUS_GEOCODER_URL,
        files={"addressFile": ("stations.csv", buffer.getvalue(), "text/csv")},
        data={"benchmark": "Public_AR_Current"},
        timeout=300,
    )
    response.raise_for_status()
    states = {row[0]: row[3] for row in rows}
    streets = {row[0]: row[1] for row in rows}
    found = {}
    for line in csv.reader(io.StringIO(response.text)):
        if len(line) < 6 or line[2] != "Match":
            continue
        station_id, matched = int(line[0]), line[4]
        # Reject a house number that was not in the source, and any other state.
        invented = matched[:1].isdigit() and not streets[station_id][:1].isdigit()
        parts = [part.strip() for part in matched.split(",")]
        if invented or states[station_id] not in parts:
            continue
        longitude, latitude = (float(value) for value in line[5].split(","))
        found[station_id] = ((latitude, longitude), matched)
    return found


# --- Pipeline -------------------------------------------------------------------


@dataclass
class GeocodeReport:
    stations_processed: int = 0
    resolved: int = 0
    unresolved: int = 0
    invalid_coordinates: int = 0
    by_precision: dict[str, int] = field(default_factory=dict)
    by_source: dict[str, int] = field(default_factory=dict)
    exit_addresses: int = 0
    exit_fallback_reasons: dict[str, int] = field(default_factory=dict)
    census_addresses_sent: int = 0
    census_matches_accepted: int = 0
    states_without_exit_data: list[str] = field(default_factory=list)
    unresolved_stations: list[dict] = field(default_factory=list)


def apply_match(station: FuelStation, match: Match | None, reason: str = "") -> None:
    """Validate a match and store it on the (unsaved) station."""
    station.latitude = station.longitude = None
    station.coordinate_precision = station.coordinate_source = ""
    if match is None:
        station.geocode_status = Status.UNRESOLVED
        station.geocode_note = reason[:255]
    elif not is_within_us_bounds(*match.point):
        station.geocode_status = Status.INVALID
        station.geocode_note = f"{match.source} returned {match.point}, outside the USA"[:255]
    else:
        station.geocode_status = Status.RESOLVED
        station.latitude = f"{match.point[0]:.6f}"
        station.longitude = f"{match.point[1]:.6f}"
        station.coordinate_precision = match.precision
        station.coordinate_source = match.source
        station.geocode_note = (match.note or reason)[:255]


GEOCODE_FIELDS = ["latitude", "longitude", "geocode_status", "coordinate_precision",
                  "coordinate_source", "geocode_note"]


def geocode_stations(
    stations: list[FuelStation],
    cities: CityIndex,
    load_exits: Callable[[str], ExitIndex],
    run_census: Callable[[list[tuple[int, str, str, str]]], dict[int, tuple[Point, str]]],
    find_town: Callable[[str, str], Point | None],
) -> GeocodeReport:
    """Resolve and save the given stations. Providers are passed in so tests can fake them."""
    report = GeocodeReport(stations_processed=len(stations))
    reasons: dict[int, str] = {}
    matches: dict[int, Match] = {}
    towns = {s.opis_id: cities.find(s.state, s.city) for s in stations}
    by_state: dict[str, list[FuelStation]] = defaultdict(list)
    for station in stations:
        by_state[station.state].append(station)

    # 1. Highway exits, one state at a time.
    for state, members in sorted(by_state.items()):
        with_exit = [s for s in members if parse_exit(s.address)]
        report.exit_addresses += len(with_exit)
        if not with_exit:
            continue
        try:
            index = load_exits(state)
        except ConnectionError as exc:
            logger.warning("%s", exc)
            report.states_without_exit_data.append(state)
            for station in with_exit:
                reasons[station.opis_id] = "exit data unavailable"
            continue
        for station in with_exit:
            match, reason = index.find(station.address, towns[station.opis_id])
            if match:
                matches[station.opis_id] = match
            else:
                reasons[station.opis_id] = reason
        logger.info("%s: %s exit addresses checked", state, len(with_exit))
    for reason in reasons.values():
        key = re.sub(r"exit \d+", "exit", reason)
        report.exit_fallback_reasons[key] = report.exit_fallback_reasons.get(key, 0) + 1

    # 2. Street addresses and intersections, in batches.
    queries = [(s.opis_id, text, s.city, s.state) for s in stations
               if s.opis_id not in matches and (text := census_query(s.address))]
    report.census_addresses_sent = len(queries)
    for start in range(0, len(queries), CENSUS_BATCH_SIZE):
        try:
            found = run_census(queries[start:start + CENSUS_BATCH_SIZE])
        except requests.RequestException as exc:
            logger.error("Census batch at %s failed: %s", start, exc)
            continue
        for opis_id, (point, matched) in found.items():
            near = [t for t in towns[opis_id]
                    if haversine_miles(*point, *t) <= MAX_MILES_FROM_CITY]
            if near or not towns[opis_id]:
                matches[opis_id] = Match(point, Precision.STREET, SOURCE_STREET, matched)
                report.census_matches_accepted += 1

    # 3. The town itself.
    for station in stations:
        if station.opis_id in matches:
            continue
        points = towns[station.opis_id]
        reason = reasons.get(station.opis_id, "address is not specific enough to geocode")
        if len(points) == 1:
            matches[station.opis_id] = Match(points[0], Precision.CITY, SOURCE_CITY, reason)
            continue
        if len(points) > 1:
            reasons[station.opis_id] = f"{len(points)} towns in {station.state} share this name"
            continue
        point = find_town(station.city, station.state)
        if point:
            matches[station.opis_id] = Match(point, Precision.CITY, SOURCE_CITY_OSM, reason)
        else:
            reasons[station.opis_id] = "town not found in Census Gazetteer or Nominatim"

    for station in stations:
        apply_match(station, matches.get(station.opis_id), reasons.get(station.opis_id, ""))
    FuelStation.objects.bulk_update(stations, GEOCODE_FIELDS, batch_size=500)
    summarize(stations, report)
    return report


def summarize(stations: Iterable[FuelStation], report: GeocodeReport) -> None:
    """Fill the outcome counts of the report from the stations' final state."""
    for station in stations:
        if station.geocode_status == Status.RESOLVED:
            report.resolved += 1
            for counts, key in ((report.by_precision, str(station.coordinate_precision)),
                                (report.by_source, station.coordinate_source)):
                counts[key] = counts.get(key, 0) + 1
            continue
        if station.geocode_status == Status.INVALID:
            report.invalid_coordinates += 1
        else:
            report.unresolved += 1
        report.unresolved_stations.append({
            "opis_id": station.opis_id, "name": station.name, "address": station.address,
            "city": station.city, "state": station.state, "reason": station.geocode_note,
        })


# --- Reusable coordinate file -----------------------------------------------------

EXPORT_COLUMNS = ["opis_id", "address", "city", "state", "latitude", "longitude",
                  "precision", "source", "note"]


def export_coordinates(path: Path) -> int:
    """Save resolved coordinates so another machine can skip the slow downloads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stations = FuelStation.objects.filter(geocode_status=Status.RESOLVED)
    count = 0
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(EXPORT_COLUMNS)
        for s in stations:
            writer.writerow([s.opis_id, s.address, s.city, s.state, s.latitude, s.longitude,
                             s.coordinate_precision, s.coordinate_source, s.geocode_note])
            count += 1
    return count


def load_coordinates(path: Path, stations: list[FuelStation]) -> list[FuelStation]:
    """Apply a previously exported file. Returns the stations it did not cover.

    A row is used only if the station's address is still the one that was geocoded.
    """
    with path.open(newline="", encoding="utf-8") as handle:
        rows = {int(row["opis_id"]): row for row in csv.DictReader(handle)}
    covered, remaining = [], []
    for station in stations:
        row = rows.get(station.opis_id)
        if row is None or any(row[name] != getattr(station, name)
                              for name in ("address", "city", "state")):
            remaining.append(station)
            continue
        point = (float(row["latitude"]), float(row["longitude"]))
        apply_match(station, Match(point, row["precision"], row["source"], row["note"]))
        covered.append(station)
    FuelStation.objects.bulk_update(covered, GEOCODE_FIELDS, batch_size=500)
    return remaining
