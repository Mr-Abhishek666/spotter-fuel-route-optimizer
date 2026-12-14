# Spotter Labs Fuel Route Optimizer

A Django REST API that takes a start and a destination in the USA and returns the road route, the cheapest fuel stops along it, how much to buy at each, and the total cost. Prices come from the supplied OPIS CSV.

- Vehicle: 500-mile range, 10 MPG, 50-gallon tank.
- One routing request per new route, none for a repeated one.
- Exact cost minimization, checked against an independent exhaustive solver.
- Demo map at `/`.

## Quick start (Windows, XAMPP)

Requirements: Python 3.12 or newer and XAMPP with **MariaDB 10.11 or newer** (required by Django 6.1). Stock XAMPP 8.2.12 ships MariaDB 10.4, which is too old. Check yours with `C:\xampp\mysql\bin\mysql.exe --version`, using your own XAMPP folder.

1. Start MySQL in the XAMPP Control Panel and create the database, in phpMyAdmin (<http://localhost/phpmyadmin>) or the SQL console:

   ```sql
   CREATE DATABASE IF NOT EXISTS fuel_optimizer_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   ```

2. Install and configure:

   ```powershell
   cd path\to\FuelRouteOptimizer
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   Copy-Item .env.example .env
   python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
   ```

   Put the printed key in `DJANGO_SECRET_KEY` in `.env`, inside the single quotes. Set `DB_PASSWORD` if your root account has one.

3. Create the tables and load the data:

   ```powershell
   python manage.py migrate
   python manage.py import_fuel_stations
   python manage.py geocode_fuel_stations --offline
   ```

   Expect 6,626 stations, 6,588 of them with coordinates. `--offline` loads the coordinates supplied in `data/processed/` without contacting any service. Nothing needs to be geocoded again.

4. Run it:

   ```powershell
   python manage.py runserver 127.0.0.1:8010
   ```

   Open <http://127.0.0.1:8010/> for the map. Any free port works.

## API

`POST /api/v1/route/optimize/`

```powershell
$body = '{"start": "Chicago, IL", "destination": "Denver, CO"}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8010/api/v1/route/optimize/ -ContentType application/json -Body $body
```

Response from the running application, shortened (the geometry has 808 points and some fields are omitted):

```json
{
  "success": true,
  "start": {"query": "Chicago, IL", "state": "IL", "latitude": 41.8755616, "longitude": -87.6244212, "resolved_name": "Chicago, South Chicago Township, Cook County, Illinois, United States"},
  "destination": {"query": "Denver, CO", "state": "CO", "latitude": 39.7392364, "longitude": -104.984862, "resolved_name": "Denver, Colorado, United States"},
  "route": {
    "distance_miles": 1004.35,
    "duration_minutes": 1066.5,
    "geometry": {"type": "LineString", "coordinates": [[-87.624351, 41.875563], [-87.624328, 41.874452]]}
  },
  "vehicle": {"max_range_miles": 500.0, "miles_per_gallon": 10.0, "tank_capacity_gallons": 50.0, "initial_fuel_gallons": 50.0},
  "fuel_summary": {
    "total_gallons_consumed": 101.8217, "route_gallons": 100.4351, "detour_gallons": 1.3866,
    "total_gallons_purchased": 51.8217, "gallons_remaining_at_destination": 0.0,
    "total_fuel_cost": 145.86, "currency": "USD", "number_of_stops": 2
  },
  "fuel_stops": [
    {
      "stop_number": 1, "station_id": 69840, "station_name": "KUM & GO #0370",
      "address": "I-80, EXIT 439 & SR-370", "city": "Gretna", "state": "NE",
      "latitude": 41.127917, "longitude": -96.196863, "coordinate_precision": "city",
      "distance_from_previous_stop_miles": 483.44, "price_per_gallon": 2.92066666,
      "gallons_purchased": 6.6835, "cost": 19.52,
      "range_on_arrival_miles": 16.56, "remaining_range_miles": 83.4
    },
    {
      "stop_number": 2, "station_id": 68368, "station_name": "AKAL TRAVEL CENTER",
      "address": "I-80 EX 360", "city": "Waco", "state": "NE",
      "latitude": 40.897, "longitude": -97.461747, "coordinate_precision": "city",
      "distance_from_previous_stop_miles": 83.4, "price_per_gallon": 2.799,
      "gallons_purchased": 45.1382, "cost": 126.34,
      "range_on_arrival_miles": 0.0, "remaining_range_miles": 451.38
    }
  ],
  "final_leg": {"distance_miles": 451.382, "remaining_range_miles": 0.0},
  "assumptions": ["..."],
  "meta": {"routing_provider": "OSRM", "external_routing_api_calls": 0, "external_geocoding_api_calls": 0, "candidate_stations": 199, "...": "..."}
}
```

**Houston to Dallas returns no fuel stops and a cost of 0.** It is 239 miles, and the vehicle starts with a full tank that is not charged. Use a route over 500 miles to see stops.

| Field | Meaning |
|---|---|
| `total_gallons_consumed` | Fuel burned on the route and on detours to stations |
| `total_gallons_purchased` | Fuel bought on the way, excluding the starting tank |
| `total_fuel_cost` | Sum of `cost` over the stops |
| `distance_from_previous_stop_miles` | Miles driven since the last stop, detours included |
| `remaining_range_miles` | Range when leaving the stop |
| `detour_miles_each_way` | Estimated drive from the route to the station, included in the leg distances |
| `coordinate_precision` | `exit`, `street` or `city`, see below |
| `is_approximate_location` | `true` when the position is the town, not the station |
| `route_from_cache` | `true` when the route was reused, so `external_routing_api_calls` is 0 |

Errors share one format: `{"success": false, "error": {"code": "...", "message": "...", "details": {}}}`.

| Status | Codes |
|---|---|
| 400 | `invalid_input`, `parse_error`, `location_not_found`, `location_outside_usa`, `ambiguous_location`, `same_location` |
| 422 | `route_not_found`, `no_feasible_fuel_plan` |
| 429 | `throttled` (30 requests per minute by default) |
| 502, 504 | `provider_error`, `provider_timeout` |
| 503 | `station_data_missing` |

A Postman collection with checks is in `postman/`. Import it and adjust `baseUrl` if needed.

## Architecture

```
request ─> views ─> serializers (validate)
             └─> services/planner
                   ├─ geocoding         place name -> coordinates  (Nominatim, cached in MariaDB)
                   ├─ routing           one OSRM request           (cached in memory)
                   ├─ route_processor   stations along the route   (one query + NumPy)
                   └─ optimizer         cheapest plan              (pure Python/NumPy, no Django)

offline:  import_fuel_stations ─> station_loader
          geocode_fuel_stations ─> station_geocoding
```

Stack: Python 3.14, Django 6.1, Django REST Framework, MariaDB through mysqlclient, Pandas, NumPy, Requests, Leaflet.

Project settings live in `.env`. See `.env.example`. There is no SQLite fallback: without MariaDB the application fails with a clear error.

## Station data

`import_fuel_stations` validates the CSV and is safe to re-run. The source file is never changed.

| | |
|---|---|
| Source rows | 8,151 |
| Canadian rows excluded | 620 |
| Valid US rows | 7,531 |
| Repeated rows for the same station | 905 |
| Invalid prices | 0 |
| **US stations stored** | **6,626** |

487 stations appear with several different prices and the file gives no date or fuel grade to choose by. The **lower median** is used, which is always a price from the file. The minimum, maximum and number of quotes are stored too.

### Coordinates

The file has no coordinates and only a handful of street addresses. Most addresses are highway exits. In a sample of 30, the US Census geocoder matched 5, and at least two of those were wrong: it read `EXIT 50 & US-31` as house number 50. Stations are therefore resolved by the best trustworthy method:

| Precision | Method | Stations |
|---|---|---|
| `exit` | Exit number, highway and state matched to OpenStreetMap | 153 |
| `street` | US Census batch geocoder, for street addresses and surface-road intersections only | 167 |
| `city` | Reference point of the station's town (Census Gazetteer, or Nominatim for 194 stations) | 6,268 |
| none | Unresolved, not used for planning | 38 |

**Most positions are therefore approximate.** On the 150 stations in Alabama and Arkansas where both were available, the town point was a median of 2.6 miles from the real exit, 90% were within 5.9 miles, and 97% within the 10-mile corridor.

Exit data covers only Alabama and Arkansas. The public Overpass servers ask not to be used for automated jobs, so the remaining downloads were stopped. To complete it, set `OVERPASS_URLS` to your own Overpass instance and run `python manage.py geocode_fuel_stations --refresh`.

The 38 unresolved stations are in towns that share a name with another town in the same state. They are listed with reasons in `docs/reports/geocoding_report.json`. Nothing is guessed.

`geocode_fuel_stations` loads `data/processed/station_coordinates.csv`, so a new installation needs no downloads for the resolved stations. Without `--offline` it then retries the unresolved ones online. `--refresh` resolves every station again.

## Optimization

The model, the proof idea and its limits are in [docs/ALGORITHM.md](docs/ALGORITHM.md). In short: it is a dynamic program over stations in route order and fuel on arrival. It fills up before dearer stations, buys just enough to reach cheaper ones, charges detours, and works in exact integers.

Assumptions (also returned by the API):

- The vehicle starts with a full tank that is not charged, and may arrive empty.
- Partial refuelling is allowed. Only fuel bought on the trip is charged.
- No safety reserve is kept, so a plan may reach a cheaper station or the destination with an empty tank.
- Stations within 10 miles of the route are considered. Detours are estimated at 1.3 times the straight-line distance each way.

## External services

| Service | Used for | Requests |
|---|---|---|
| [OSRM](https://project-osrm.org/) | Route | 1 per new route, 0 when cached (1 hour) |
| [Nominatim](https://nominatim.org/) | Start and destination | 0 to 2, at most 1 per second, cached permanently |
| US Census, OpenStreetMap | Station coordinates | Only in `geocode_fuel_stations` |

OSRM was chosen because it is open source, needs no key, and returns distance, duration and full geometry in one call:

```
GET https://router.project-osrm.org/route/v1/driving/{lon},{lat};{lon},{lat}?overview=full&geometries=geojson&steps=false
```

Its limits: the public server is a **demo**, with no uptime guarantee and not meant for heavy or production use. It uses a car profile, so truck restrictions are ignored, and it has no live traffic. For production, host OSRM yourself (`OSRM_BASE_URL`), or add a class with the `RoutingProvider` interface for Valhalla, GraphHopper, openrouteservice, Mapbox or Google. The same applies to Nominatim.

Attribution: map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the ODbL. This also covers the OpenStreetMap-derived rows in `station_coordinates.csv`. Town and street data: US Census Bureau.

## Tests

```powershell
python manage.py test
```

The tests run on a temporary MariaDB database, and a guard makes any real network request fail. The MariaDB user must be allowed to create a database.

Latest result: 91 tests, all passing, also reproduced in a clean copy with a new virtual environment. Details and measured performance are in [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md). A leg-by-leg check of New York to Los Angeles is in [docs/audit/AUDIT_REPORT.md](docs/audit/AUDIT_REPORT.md).

## Limitations

- Most station positions are town-level, so a planned stop can be a few miles from the pump. Confirm the location before relying on a plan that arrives with little fuel.
- There is no fuel reserve. Lower `VEHICLE_RANGE_MILES` to add one.
- Only money is minimized, so a plan can include a very small purchase that saves a few cents.
- Prices are those in the file, not live. Coverage is thin in some states, for example 16 source rows in California.
- The route and rate-limit caches are per process. Use a shared cache when running several workers.
- `runserver` is for development. In production set `DJANGO_DEBUG=False`, serve over HTTPS and use a WSGI server.
