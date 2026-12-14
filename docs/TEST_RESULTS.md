# Test and performance results

Recorded on 14 December 2026 on the development laptop: Windows 11, Python 3.14.6, Django 6.1.4, MariaDB 10.11.19.

## Automated tests

`python manage.py test`: **91 run, 91 passed, 0 failed, 0 skipped** (0.8 s, on a temporary MariaDB database, with no network access).

| File | Covers |
|---|---|
| `test_station_loader.py` | CSV columns, states, duplicates, prices, re-import |
| `test_station_geocoding.py` | Address parsing, exit matching, Census answers, fallbacks, missing and invalid coordinates |
| `test_routing.py` | OSRM and Nominatim success and failures, route projection, corridor |
| `test_optimizer.py` | Hand-calculated scenarios, range boundaries, 400 random routes against an exhaustive solver |
| `test_api.py` | Full requests, response structure, every error type, rate limit |

## Clean installation

Migrations, CSV import and `geocode_fuel_stations --offline` were run on an empty temporary database: 6,626 stations, 6,588 with coordinates. The temporary database was then dropped.

The 91 tests were also run in a clean copy holding only the files Git would commit, in a new virtual environment built from `requirements.txt`: all passed.

## Postman collection

Run against that clean copy with Newman, Postman's command-line runner: **6 requests, 14 checks, 0 failed**.

## Live requests

Real calls to the public OSRM and Nominatim servers through the running API. For each plan a separate script replayed the fuel balance, tank limits and cost of every stop, and all were correct.

| Route | Miles | Stops | Fuel cost | Routing calls | Local processing | Total |
|---|---|---|---|---|---|---|
| Houston to Dallas | 239 | 0 | $0.00 | 1 | 10 ms | 5.5 s |
| Chicago to Denver | 1,004 | 2 | $145.86 | 1 | 54 ms | 4.5 s |
| Billings to San Diego | 1,303 | 3 | $262.73 | 1 | 74 ms | 6.5 s |
| New York to Los Angeles | 2,794 | 9 | $709.13 | 1 | 332 ms | 4.0 s |
| New York to Los Angeles, repeated | 2,794 | 9 | $709.13 | 0 | 334 ms | 0.35 s |
| Boston to San Francisco | 3,110 | 10 | $808.17 | 1 | 331 ms | 9.0 s |
| Seattle to Miami | 3,324 | 12 | $852.12 | 1 | 331 ms | 3.5 s |

Local processing covers station matching and optimization. The rest of a first request is waiting for the two public services, which also includes the one-second pause Nominatim requires between lookups. These are single measurements.

Also checked live: an ambiguous name (Springfield), places outside the USA (Toronto, Paris, San Juan), an unknown place, no road route (Honolulu), and no feasible plan (Anchorage to Seattle, where the file has no stations in Alaska).

## Not tested

- Concurrent load, and any platform other than this laptop.
