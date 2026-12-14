# Optimizer audit: New York to Los Angeles

14 December 2026

**Result:** every leg, detour, fuel balance and cost in this response is correct under the stated assumptions, and no calculation bug was found. The plan is a correct estimate, not a guarantee for a real trip, because all nine stations are placed at their town and not at the pump.

No earlier response was saved in the project. This audit uses a new one, now in `ny-la-response.json`, and its cached repeat in `ny-la-response-cached.json`. The stops and totals are the same as reported before.

## Method

A separate script recomputed everything without using the optimizer or the route-projection code. It used the response, the database and a freshly requested OSRM route. Station positions were measured against the full road line (34,835 points) instead of the simplified one. All nine stations matched the database on name, price and coordinates, and the recomputed route miles and offsets agreed within 0.05 mile.

## 1. Costs

109.45 + 74.77 + 47.88 + 24.35 + 139.95 + 72.83 + 61.69 + 86.15 + 92.06 = **$709.13**, as reported.

Each stop equals price × gallons, rounded to the cent. Without rounding each stop, the sum would be $709.145, so per-stop rounding accounts for about 1.5 cents.

## 2. Fuel

| | Gallons |
|---|---|
| Starting tank | 50.0000 |
| Purchased (sum of nine stops) | 232.8984 |
| Consumed | 282.8984 (route 279.4006, detours 3.4978) |
| **Left at the destination** | **0.0000** |

## 3. Legs

Leg = miles along the route + detour out of the last stop + detour into the next. All values are miles.

| Leg to | Available | Along route | Detour out + in | Leg | On arrival | On departure |
|---|---|---|---|---|---|---|
| 1 North Jackson, OH | 500.00 | 400.13 | 0.00 + 1.69 | 401.82 | 98.18 | 455.21 |
| 2 Utica, IL | 455.21 | 451.53 | 1.69 + 2.00 | 455.21 | 0.00 | 249.33 |
| 3 Altoona, IA | 249.33 | 246.28 | 2.00 + 1.04 | 249.33 | 0.00 | 161.81 |
| 4 Gretna, NE | 161.81 | 160.57 | 1.04 + 0.20 | 161.81 | 0.00 | 83.36 |
| 5 Waco, NE | 83.36 | 76.43 | 0.20 + 6.73 | 83.36 | 0.00 | 500.00 |
| 6 Ogallala, NE | 500.00 | 233.64 | 6.73 + 1.28 | 241.65 | 258.35 | 500.00 |
| 7 Brighton, CO | 500.00 | 189.85 | 1.28 + 1.72 | 192.85 | 307.15 | 500.00 |
| 8 Green River, UT | 500.00 | 361.51 | 1.72 + 0.25 | 363.49 | 136.51 | 398.97 |
| 9 North Las Vegas, NV | 398.97 | 396.15 | 0.25 + 2.57 | 398.97 | 0.00 | 280.48 |
| Los Angeles, CA | 280.48 | 277.92 | 2.57 + 0.00 | 280.48 | 0.00 | – |

Displayed values are rounded, so sums can differ by 0.02. Internally, distances are whole thousandths of a mile and balance exactly.

## 4 and 5. Detours, and stop 4 to stop 5

Detours are included in both consumption and reachability, at 1.3 × the straight-line offset each way.

For stop 5, the 5.18-mile offset becomes 5.18 × 1.3 = 6.73 miles. The leg is 76.43 + 0.20 + 6.73 = **83.36 miles, exactly the range available**. The optimizer bought 8.336 gallons at stop 4 for precisely this leg, detour included.

That offset comes from the town of Waco. The file gives both stations as I-80 exits, 439 and 360. Nebraska numbers its exits by mile, so they are about 79 miles apart on the road. That suggests the real leg is slightly shorter than planned.

## 6. Reachability

All ten legs are within the fuel on board and no departure exceeds 500 miles. This is confirmed for the estimated positions, not for the actual pumps.

## 7. Why the vehicle arrives with zero fuel

This is valid under the stated assumptions. Fuel left at the destination is money spent for nothing, and fuel still on board at a cheaper station could have been bought there for less. So a cheapest plan buys exactly enough to reach a cheaper station or the destination. The constraint is fuel ≥ 0, and zero satisfies it.

It is not a safe way to drive. Five stops and the destination are reached empty, and a small error in distance would mean running out. Setting `VEHICLE_RANGE_MILES=450` in `.env`, for example, keeps a 50-mile reserve, but it also models the starting tank as 45 gallons.

**Optimality:** a second solver, which makes no fill-up or arrive-empty assumptions and tries every tank level in steps of 0.02 mile, shows that no plan can cost less than $709.11 and that $709.17 is achievable. The unrounded cost of $709.145 lies between them. This applies to the 458 stations within 10 miles of the route, visited in route order.

## 8. Routing call count

Zero is correct for a cached route. In a clean process the first request made 1 call and the repeat made 0. Routes are cached for one hour in the server's memory.

## 9. Approximate positions

All nine stops had `coordinate_precision: "city"`, the map page says "approximate position", and the assumptions explain it. The word "city" alone was easy to miss, so an explicit flag was added.

## Changes made

No calculation changed.

- New per stop: `detour_miles_each_way` and `is_approximate_location`
- New in `meta`: `route_from_cache`
- Assumptions now state that there is no reserve, that each stop is rounded to the cent, and that town positions are not pump locations
- `final_leg` values are rounded to two decimals like the others
- New test that reconciles every leg using only the response

## Tests

Full suite: **91 run, 91 passed, 0 failed, 0 skipped.** The new test failed on its first run because its scenario needed only one stop, which the optimizer had correctly found. The scenario was corrected, not the optimizer.

The original CSV is unchanged (same SHA-256). The database structure and station data were not modified.

## Remaining limitations

- Town-level positions: the distance to a pump can be wrong by a few miles in either direction.
- The 1.3 detour factor is an estimate, not a routed distance.
- No fuel reserve by default.
- Only this route was audited leg by leg to this depth. Other live routes had their fuel and cost balances checked earlier, and the optimizer matches an exhaustive solver on 400 random small routes.
