# Fuel optimization algorithm

Code: `fuel_optimizer/services/optimizer.py` (search) and `route_processor.py` (stations along the route).

## 1. From a map line to a list of stops

1. OSRM returns the full road geometry. It is simplified with Douglas-Peucker (25 m tolerance), keeping the true road mile at every remaining vertex.
2. One indexed query loads the stations in the route's bounding box. A grid filter drops those not near the line.
3. The remaining stations are projected onto the nearest segment with NumPy. Each gets a **route mile** `x` and an **offset** in miles. Stations more than 10 miles away are dropped.
4. The one-way access distance is `w = offset × 1.3`. The factor turns straight-line distance into an estimate of road distance.

No external call is made per station.

## 2. Model

Driving from stop `i` to stop `j` takes `d(i, j) = w_i + (x_j − x_i) + w_j` miles, with `w = 0` at the start and destination. With capacity `C` = 500 miles, price `p_i` and fuel on arrival `g_i`, choose stops and purchases `b_i` to

```
minimize    Σ p_i · b_i
subject to  g_i + b_i − d(i, j) ≥ 0     never run dry
            g_i + b_i ≤ C               never overfill
            the tank is full at the start and that fuel is free
```

## 3. Why greedy is not enough

Always taking the cheapest reachable station ignores what lies beyond it, and the usual one-pass greedy rule is only exact when stations sit on the road. Here a detour has its own fuel cost, so the set of stops matters.

## 4. Exact search

For consecutive stops `i`, `j` in an optimal plan:

- if `p_i < p_j`, leave `i` with a **full tank** (any gallon bought at `j` could have been bought cheaper at `i`);
- if `p_i ≥ p_j`, arrive at `j` **empty** (buying later costs no more).

This is the structure described by Khuller, Malekian and Mestre in *To Fill or Not to Fill: The Gas Station Problem*. It leaves only a few possible arrival levels per station, so a dynamic program over `(station, fuel on arrival)` in route order is exact. A state is discarded when another state at the same station can be topped up to the same fuel for no more money.

Work is about `stations × stations in range × surviving states`, done as NumPy operations.

## 5. Number handling

Distances are integers in 1/1000 mile and prices integers in 10⁻⁸ USD, so the search does not round and the 500-mile limit is exact. Reported costs use `Decimal` and are rounded to cents per stop, as on a receipt. The total is the sum of those amounts.

## 6. Verification

- Hand-calculated scenarios in `tests/test_optimizer.py`, including exactly 500 miles and 500.001 miles.
- 400 random small routes compared with an independent exhaustive solver that tries every whole-unit purchase. This comparison found a real bug during development (two equal states eliminated each other), which is now fixed.
- The final plan is replayed leg by leg. A plan that would run dry or overfill raises an error instead of being returned.

## 7. Limits of the model

- "Optimal" means optimal for the stations, prices and estimated detours it is given.
- It minimizes money only. It may add a stop to save a small amount, because driver time is not priced.
- Stations are visited in route order, and a station close to two parts of a route is placed at the nearest one.
- The plan may arrive at a station or the destination with an empty tank. There is no safety reserve, because the assessment defines the range as 500 miles. Lower `VEHICLE_RANGE_MILES` to add one.
