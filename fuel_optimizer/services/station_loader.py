"""Validate the supplied price CSV and load one row per US station into the database.

The source file is opened read-only and never changed.
"""
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd
from django.db import transaction

from fuel_optimizer.models import FuelStation
from fuel_optimizer.services.geo import CANADIAN_PROVINCES, US_STATES

COLUMNS = {
    "OPIS Truckstop ID": "opis_id",
    "Truckstop Name": "name",
    "Address": "address",
    "City": "city",
    "State": "state",
    "Rack ID": "rack_id",
    "Retail Price": "price",
}
# Plausibility limits in USD per gallon. Anything outside is treated as a bad record.
MIN_PRICE, MAX_PRICE = Decimal("0.50"), Decimal("20")
PRICE_PLACES = Decimal("0.00000001")


class StationFileError(Exception):
    """The CSV is missing, unreadable or does not have the expected columns."""


@dataclass
class ImportReport:
    total_source_records: int = 0
    valid_us_records: int = 0
    excluded_non_us_records: int = 0
    unknown_state_records: int = 0
    invalid_price_records: int = 0
    invalid_other_records: int = 0
    exact_duplicate_rows: int = 0
    duplicate_records: int = 0
    stations_with_multiple_prices: int = 0
    unique_us_stations: int = 0
    stations_created: int = 0
    stations_updated: int = 0
    stations_unchanged: int = 0
    stations_not_in_file: int = 0
    excluded_by_state: dict[str, int] = field(default_factory=dict)
    rejected_rows: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def parse_price(raw: str) -> Decimal | None:
    """Return the price, or None when it is not a plausible USD-per-gallon amount."""
    try:
        price = Decimal(raw.strip().lstrip("$"))
    except InvalidOperation:
        return None
    if not price.is_finite() or not MIN_PRICE <= price <= MAX_PRICE:
        return None
    return price.quantize(PRICE_PLACES)


def read_station_file(path: Path) -> pd.DataFrame:
    """Read the CSV as text (so IDs and prices are not coerced) with clean whitespace."""
    try:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise StationFileError(f"CSV file not found: {path}") from exc
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
        raise StationFileError(f"CSV file could not be parsed: {exc}") from exc

    frame.columns = [str(column).strip() for column in frame.columns]
    missing = [column for column in COLUMNS if column not in frame.columns]
    if missing:
        raise StationFileError(f"CSV is missing required columns: {', '.join(missing)}")

    frame = frame[list(COLUMNS)].rename(columns=COLUMNS)
    for column in frame.columns:
        frame[column] = frame[column].str.replace(r"\s+", " ", regex=True).str.strip()
    frame["state"] = frame["state"].str.upper()
    return frame


def clean_stations(frame: pd.DataFrame) -> tuple[list[dict], ImportReport]:
    """Apply the row rules and collapse repeated OPIS IDs.

    The file quotes some stations several times with different prices and gives no
    date or fuel grade to choose by. The lower median is used: it is always a price
    that really appears in the file, and it resists outliers in either direction.
    The range is stored alongside it.
    """
    report = ImportReport(total_source_records=len(frame))
    excluded: dict[str, int] = {}
    grouped: dict[int, dict] = {}
    seen_rows: set[tuple] = set()

    for index, row in enumerate(frame.to_dict("records"), start=2):  # line 1 is the header
        state = row["state"]
        if state in CANADIAN_PROVINCES:
            report.excluded_non_us_records += 1
            excluded[state] = excluded.get(state, 0) + 1
            continue

        problem = None
        price = None
        if state not in US_STATES:
            report.unknown_state_records += 1
            problem = f"unknown state {state!r}"
        elif not (row["opis_id"].isdecimal() and row["rack_id"].isdecimal()):
            report.invalid_other_records += 1
            problem = "station or rack ID is not a whole number"
        elif not (row["name"] and row["city"]):
            report.invalid_other_records += 1
            problem = "name or city is blank"
        else:
            price = parse_price(row["price"])
            if price is None:
                report.invalid_price_records += 1
                problem = f"invalid price {row['price']!r}"
        if problem:
            report.rejected_rows.append({"line": index, "reason": problem})
            continue

        report.valid_us_records += 1
        identity = tuple(row.values())
        report.exact_duplicate_rows += identity in seen_rows
        seen_rows.add(identity)

        opis_id = int(row["opis_id"])
        if opis_id in grouped:
            report.duplicate_records += 1
            grouped[opis_id]["prices"].append(price)
        else:
            grouped[opis_id] = {
                "opis_id": opis_id,
                "name": row["name"],
                "address": row["address"],
                "city": row["city"],
                "state": state,
                "rack_id": int(row["rack_id"]),
                "prices": [price],
            }

    stations = []
    for station in grouped.values():
        prices = sorted(station.pop("prices"))
        report.stations_with_multiple_prices += prices[0] != prices[-1]
        stations.append({
            **station,
            "retail_price": prices[(len(prices) - 1) // 2],
            "price_min": prices[0],
            "price_max": prices[-1],
            "price_observations": len(prices),
        })
    report.unique_us_stations = len(stations)
    report.excluded_by_state = dict(sorted(excluded.items()))
    return stations, report


@transaction.atomic
def save_stations(stations: list[dict], report: ImportReport) -> None:
    """Insert or update stations. Coordinates survive unless the location text changed."""
    existing = {station.opis_id: station for station in FuelStation.objects.all()}
    to_create, to_update = [], []
    location_fields = ("address", "city", "state")

    for data in stations:
        station = existing.pop(data["opis_id"], None)
        if station is None:
            to_create.append(FuelStation(**data))
            continue
        changed = [name for name, value in data.items() if getattr(station, name) != value]
        if not changed:
            report.stations_unchanged += 1
            continue
        for name in changed:
            setattr(station, name, data[name])
        if any(name in location_fields for name in changed):
            station.latitude = station.longitude = None
            station.geocode_status = FuelStation.GeocodeStatus.PENDING
            station.coordinate_precision = station.coordinate_source = station.geocode_note = ""
        to_update.append(station)

    FuelStation.objects.bulk_create(to_create, batch_size=1000)
    FuelStation.objects.bulk_update(
        to_update,
        [name for name in COLUMNS.values() if name not in ("opis_id", "price")]
        + ["retail_price", "price_min", "price_max", "price_observations", "latitude", "longitude",
           "geocode_status", "coordinate_precision", "coordinate_source", "geocode_note"],
        batch_size=500,
    )
    report.stations_created = len(to_create)
    report.stations_updated = len(to_update)
    report.stations_not_in_file = len(existing)


def import_stations(path: Path) -> ImportReport:
    """Run the whole import: read, validate, deduplicate and save."""
    stations, report = clean_stations(read_station_file(path))
    save_stations(stations, report)
    return report
