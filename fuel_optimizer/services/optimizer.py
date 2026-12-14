"""Exact minimum-cost refuelling along a fixed route.

Model
-----
Stations are sorted by position ``x`` along a route of length ``D``. Reaching the pump
of station ``i`` from the route takes ``w_i`` miles, and the same again to return.
Driving from stop ``i`` to the next stop ``j`` therefore uses::

    d(i, j) = w_i + (x_j - x_i) + w_j          (w = 0 at the start and the destination)

Let ``C`` be the tank capacity in miles of range, ``p_i`` the price and ``g_i`` the fuel
on arrival. We choose the stops and the purchases ``b_i`` to

    minimize    sum p_i * b_i
    subject to  g_j = g_i + b_i - d(i, j) >= 0     never run dry
                g_i + b_i <= C                     never overfill
                g_start + b_start = initial fuel   (a full tank by default, not charged)

Why a small search is exact
---------------------------
For two consecutive stops ``i`` then ``j`` of some optimal plan (Khuller, Malekian and
Mestre, "To Fill or Not to Fill: The Gas Station Problem"):

* if ``p_i <  p_j``, fill the tank at ``i``: moving fuel bought at ``j`` to ``i`` saves money;
* if ``p_i >= p_j``, arrive at ``j`` empty: moving fuel from ``i`` to ``j`` costs no more.
  The destination behaves like a free station, so the plan ends with an empty tank
  whenever fuel had to be bought.

So only finitely many arrival levels can occur at each station: zero, or a full tank
minus the distance from an earlier stop. The dynamic program visits stations in route
order and keeps, per station, the (arrival fuel, cost so far) states that are not
dominated. State A dominates B at station ``i`` when buying the missing fuel at ``p_i``
makes A at least as full for no more money::

    cost_A + p_i * max(0, g_B - g_A) <= cost_B

With ``n`` stations, at most ``m`` of them in range of each other, and ``s`` surviving
states per station (a handful in practice) the search takes O(n * m * s) vectorized steps.

Arithmetic
----------
Distances are integers in 1/1000 mile and prices integers in 1e-8 USD, so the search has
no rounding error and the 500-mile limit is exact. Reported money uses ``Decimal``.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

MILE_UNITS = 1000
PRICE_UNITS = 10**8
CENT = Decimal("0.01")
GALLON_PLACES = Decimal("0.0001")
MILE_PLACES = Decimal("0.001")


class InfeasibleRoute(Exception):
    """No sequence of stops gets the vehicle to the destination."""

    def __init__(self, reachable_mile: Decimal, next_mile: Decimal):
        self.reachable_mile = reachable_mile  # last position with fuel that can be reached
        self.next_mile = next_mile  # next station, or the destination
        super().__init__(f"Out of range between mile {reachable_mile} and mile {next_mile}")


@dataclass(frozen=True)
class Stop:
    """A station as the optimizer sees it. ``access_miles`` is the one-way detour."""

    route_mile: Decimal
    price: Decimal
    access_miles: Decimal = Decimal(0)


@dataclass(frozen=True)
class Purchase:
    index: int  # position in the input sequence
    miles_from_previous: Decimal
    arrival_range_miles: Decimal
    departure_range_miles: Decimal
    gallons: Decimal
    cost: Decimal


@dataclass(frozen=True)
class FuelPlan:
    purchases: tuple[Purchase, ...]
    miles_driven: Decimal  # route plus detours
    final_leg_miles: Decimal
    final_range_miles: Decimal
    gallons_consumed: Decimal
    gallons_purchased: Decimal
    gallons_remaining: Decimal
    total_cost: Decimal


def _units(miles: Decimal) -> int:
    return int((Decimal(miles) * MILE_UNITS).to_integral_value(ROUND_HALF_UP))


def _miles(units: int) -> Decimal:
    return (Decimal(units) / MILE_UNITS).quantize(MILE_PLACES)


def _prune(fuel: np.ndarray, cost: np.ndarray, price: int) -> np.ndarray:
    """Indexes of the non-dominated states."""
    limit = np.iinfo(np.int64).max
    order = np.lexsort((cost, -fuel))  # fullest first, then cheapest
    c = cost[order]
    # Drop states no cheaper than one with at least as much fuel (this removes ties too).
    order = order[c < np.concatenate(([limit], np.minimum.accumulate(c)[:-1]))]
    # Drop states no cheaper than an emptier one that is topped up at this station.
    netted = cost[order] - price * fuel[order]
    emptier = np.concatenate((np.minimum.accumulate(netted[::-1])[::-1][1:], [limit]))
    return order[netted < emptier]


def optimize(
    route_miles: Decimal,
    stops: Sequence[Stop],
    range_miles: Decimal = Decimal(500),
    miles_per_gallon: Decimal = Decimal(10),
    initial_range_miles: Decimal | None = None,
) -> FuelPlan:
    """Return the cheapest feasible plan, or raise ``InfeasibleRoute``."""
    destination, capacity = _units(route_miles), _units(range_miles)
    initial = capacity if initial_range_miles is None else _units(initial_range_miles)
    if destination < 0 or capacity <= 0 or not 0 <= initial <= capacity:
        raise ValueError("Route length, range and initial fuel must be non-negative and fit")
    if any(stop.price <= 0 or stop.access_miles < 0 for stop in stops):
        raise ValueError("Prices must be positive and detours non-negative")
    if destination <= initial:
        return _build_plan([], destination, initial, stops, miles_per_gallon)

    positions = [min(max(_units(s.route_mile), 0), destination) for s in stops]
    # Stations at the same point are visited from the dearest to the cheapest.
    order = sorted(range(len(stops)), key=lambda i: (positions[i], -stops[i].price))
    x = [positions[i] for i in order] + [destination]
    w = [_units(stops[i].access_miles) for i in order] + [0]
    p = [int(Decimal(stops[i].price) * PRICE_UNITS) for i in order] + [0]
    count = len(order)
    xs, ws, ps = (np.array(values, np.int64) for values in (x, w, p))

    # Every state ever kept, in station order. `parent` is a row number, -1 is the start.
    size = 1024
    table = {name: np.empty(size, np.int64) for name in ("node", "fuel", "cost", "parent")}
    rows = 0
    first_row = [0] * (count + 1)  # first state row of each station
    window = 0  # first station that can still be in range

    for j in range(count + 1):
        first_row[j] = rows
        while window < j and x[j] - x[window] > capacity:
            window += 1
        lo = first_row[window]
        node = table["node"][lo:rows]
        fuel = table["fuel"][lo:rows]
        cost = table["cost"][lo:rows]
        distance = ws[node] + x[j] - xs[node] + w[j]
        price = ps[node]
        need = distance - fuel

        # p_i < p_j: leave with a full tank.  p_i >= p_j: buy just enough to arrive empty.
        fill = price < p[j]
        bought = np.where(fill, capacity - fuel, need)
        usable = (distance <= capacity) & (bought > 0)
        arrivals = np.where(fill, capacity - distance, 0)[usable]
        costs = (cost + price * bought)[usable]
        parents = np.flatnonzero(usable) + lo

        direct = x[j] + w[j]
        if direct <= initial:
            arrivals = np.append(arrivals, initial - direct)
            costs = np.append(costs, 0)
            parents = np.append(parents, -1)
        if not len(arrivals):
            continue
        if j == count:
            best = int(costs.argmin())
            chain = _trace(table, int(parents[best]))
            legs = [(order[int(table["node"][row])], int(table["fuel"][row])) for row in chain]
            return _build_plan(legs, destination, initial, stops, miles_per_gallon, capacity)

        kept = _prune(arrivals, costs, p[j])
        while rows + len(kept) > size:
            size *= 2
            table = {name: np.resize(column, size) for name, column in table.items()}
        new = slice(rows, rows + len(kept))
        table["node"][new] = j
        table["fuel"][new] = arrivals[kept]
        table["cost"][new] = costs[kept]
        table["parent"][new] = parents[kept]
        rows += len(kept)

    raise _explain_gap(x, w, table["node"][:rows], capacity, initial)


def _trace(table: dict[str, np.ndarray], row: int) -> list[int]:
    """Follow parent links back to the start. Returns state rows in travel order."""
    chain = []
    while row != -1:
        chain.append(row)
        row = int(table["parent"][row])
    return chain[::-1]


def _explain_gap(x, w, reached: np.ndarray, capacity: int, initial: int) -> InfeasibleRoute:
    """Locate the stretch that cannot be crossed, for a useful error message."""
    reached_nodes = set(reached.tolist())
    last = max(reached_nodes, default=None)
    ahead = [x[j] for j in range(len(x)) if j not in reached_nodes
             and (last is None or x[j] >= x[last])]
    return InfeasibleRoute(_miles(x[last] if last is not None else 0), _miles(min(ahead)))


def _build_plan(
    legs: list[tuple[int, int]],
    destination: int,
    initial: int,
    stops: Sequence[Stop],
    miles_per_gallon: Decimal,
    capacity: int = 0,
) -> FuelPlan:
    """Replay the chosen stops and turn integer units into reported quantities.

    ``legs`` holds (station index, fuel on arrival). Each purchase is recomputed from the
    fuel balance, so the plan is verified independently of the search.
    """
    purchases = []
    fuel, position, access = initial, 0, 0
    driven = bought_total = 0
    total_cost = Decimal(0)

    def gallons(units: int) -> Decimal:
        return (Decimal(units) / MILE_UNITS / miles_per_gallon).quantize(GALLON_PLACES)

    for number, (index, expected) in enumerate(legs):
        stop = stops[index]
        at = min(max(_units(stop.route_mile), 0), destination)
        stop_access = _units(stop.access_miles)
        distance = access + at - position + stop_access
        arrival = fuel - distance
        if arrival != expected or arrival < 0:
            raise AssertionError("Fuel plan does not balance")

        # Departure fuel follows from the arrival level at the next stop.
        if number + 1 < len(legs):
            next_index, next_arrival = legs[number + 1]
            next_at = min(max(_units(stops[next_index].route_mile), 0), destination)
            next_distance = (
                stop_access + next_at - at + _units(stops[next_index].access_miles)
            )
        else:
            next_distance, next_arrival = stop_access + destination - at, 0
        departure = next_distance + next_arrival
        bought = departure - arrival
        if bought <= 0 or departure > capacity:
            raise AssertionError("Fuel plan violates the tank limits")

        cost = (
            stop.price * Decimal(bought) / MILE_UNITS / miles_per_gallon
        ).quantize(CENT, ROUND_HALF_UP)
        purchases.append(Purchase(index, _miles(distance), _miles(arrival), _miles(departure),
                                  gallons(bought), cost))
        driven += distance
        bought_total += bought
        total_cost += cost
        fuel, position, access = departure, at, stop_access

    final_leg = access + destination - position
    if fuel < final_leg:
        raise AssertionError("Fuel plan does not reach the destination")
    driven += final_leg
    return FuelPlan(
        purchases=tuple(purchases),
        miles_driven=_miles(driven),
        final_leg_miles=_miles(final_leg),
        final_range_miles=_miles(fuel - final_leg),
        gallons_consumed=gallons(driven),
        gallons_purchased=gallons(bought_total),
        gallons_remaining=gallons(fuel - final_leg),
        total_cost=total_cost.quantize(CENT),
    )
