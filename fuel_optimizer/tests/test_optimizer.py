"""Deterministic scenarios plus a comparison with an independent exhaustive solver."""
import random
from decimal import Decimal as D

from django.test import SimpleTestCase

from fuel_optimizer.services.optimizer import InfeasibleRoute, Stop, optimize


def stops(*rows) -> list[Stop]:
    return [Stop(D(str(row[0])), D(str(row[1])), D(str(row[2])) if len(row) > 2 else D(0))
            for row in rows]


class OptimizerScenarioTests(SimpleTestCase):
    def test_short_route_buys_nothing(self):
        plan = optimize(D(239), stops((100, "2.00")))
        self.assertEqual(plan.purchases, ())
        self.assertEqual(plan.total_cost, D("0.00"))
        self.assertEqual(plan.gallons_consumed, D("23.9"))
        self.assertEqual(plan.gallons_remaining, D("26.1"))

    def test_one_stop_buys_only_the_shortfall(self):
        plan = optimize(D(700), stops((400, "3.00")))
        self.assertEqual([p.index for p in plan.purchases], [0])
        stop = plan.purchases[0]
        self.assertEqual(stop.arrival_range_miles, D(100))
        self.assertEqual(stop.gallons, D(20))  # 200 more miles at 10 MPG
        self.assertEqual(stop.cost, D("60.00"))
        self.assertEqual(plan.final_range_miles, D(0))

    def test_multiple_stops(self):
        plan = optimize(D(1400), stops((450, "3.00"), (900, "3.00"), (1300, "3.00")))
        self.assertGreaterEqual(len(plan.purchases), 2)
        self.assertEqual(plan.gallons_purchased, D(90))  # 140 used, 50 on board
        self.assertEqual(plan.total_cost, D("270.00"))

    def test_prefers_cheapest_reachable_station(self):
        plan = optimize(D(600), stops((200, "3.50"), (300, "2.90"), (400, "3.10")))
        self.assertEqual([p.index for p in plan.purchases], [1])
        self.assertEqual(plan.total_cost, D("29.00"))

    def test_unreachable_cheaper_station_needs_a_bridge_purchase(self):
        # The $2 station is past the first tank, so buy just enough at $4 to get there.
        plan = optimize(D(900), stops((450, "4.00"), (600, "2.00")))
        self.assertEqual([p.index for p in plan.purchases], [0, 1])
        self.assertEqual([p.gallons for p in plan.purchases], [D(10), D(30)])
        self.assertEqual(plan.total_cost, D("100.00"))

    def test_fills_up_before_more_expensive_stations(self):
        plan = optimize(D(1000), stops((300, "3.00"), (600, "4.00")))
        first, second = plan.purchases
        self.assertEqual(first.departure_range_miles, D(500))
        self.assertEqual(first.gallons, D(30))
        self.assertEqual(second.gallons, D(20))
        self.assertEqual(plan.total_cost, D("170.00"))

    def test_detour_outweighs_a_slightly_lower_price(self):
        on_route, detour = (300, "3.00"), (300, "2.95", 8)
        plan = optimize(D(600), stops(on_route, detour))
        self.assertEqual([p.index for p in plan.purchases], [0])

    def test_detour_is_taken_when_it_pays_and_its_fuel_is_counted(self):
        plan = optimize(D(890), stops((400, "4.00"), (400, "3.00", 5)))
        self.assertEqual([p.index for p in plan.purchases], [1])
        self.assertEqual(plan.miles_driven, D(900))
        self.assertEqual(plan.gallons_consumed, D(90))
        self.assertEqual(plan.gallons_purchased, D(40))
        self.assertEqual(plan.total_cost, D("120.00"))

    def test_detour_can_put_a_station_out_of_range(self):
        with self.assertRaises(InfeasibleRoute):
            optimize(D(900), stops((498, "3.00", 5)))

    def test_route_of_exactly_one_tank(self):
        plan = optimize(D(500), [])
        self.assertEqual(plan.purchases, ())
        self.assertEqual(plan.final_range_miles, D(0))

    def test_route_just_over_one_tank(self):
        with self.assertRaises(InfeasibleRoute):
            optimize(D("500.001"), [])

    def test_legs_of_exactly_the_full_range(self):
        plan = optimize(D(1500), stops((500, "3.00"), (1000, "3.00")))
        self.assertEqual([p.gallons for p in plan.purchases], [D(50), D(50)])
        self.assertTrue(all(p.arrival_range_miles == 0 for p in plan.purchases))

    def test_leg_just_over_the_range(self):
        with self.assertRaises(InfeasibleRoute) as caught:
            optimize(D(1500), stops((500, "3.00"), ("1000.001", "3.00")))
        self.assertEqual(caught.exception.reachable_mile, D(500))
        self.assertEqual(caught.exception.next_mile, D("1000.001"))

    def test_no_stations_on_a_long_route(self):
        with self.assertRaises(InfeasibleRoute) as caught:
            optimize(D(800), [])
        self.assertEqual(caught.exception.reachable_mile, D(0))
        self.assertEqual(caught.exception.next_mile, D(800))

    def test_destination_beyond_the_last_station(self):
        with self.assertRaises(InfeasibleRoute) as caught:
            optimize(D(1100), stops((300, "3.00"), (550, "3.00")))
        self.assertEqual(caught.exception.reachable_mile, D(550))
        self.assertEqual(caught.exception.next_mile, D(1100))

    def test_partial_initial_fuel(self):
        plan = optimize(D(300), stops((50, "3.00")), initial_range_miles=D(100))
        self.assertEqual(plan.gallons_purchased, D(20))

    def test_costs_are_rounded_per_stop_and_add_up(self):
        plan = optimize(D(1300), stops((400, "3.00733333"), (800, "2.99999999"), (900, "3.111")))
        self.assertEqual(plan.total_cost, sum(p.cost for p in plan.purchases))
        for purchase in plan.purchases:
            self.assertEqual(purchase.cost, purchase.cost.quantize(D("0.01")))

    def test_input_order_does_not_matter(self):
        rows = [(900, "3.2"), (450, "3.0"), (600, "2.8")]
        plan = optimize(D(1200), stops(*rows))
        same = optimize(D(1200), stops(*sorted(rows)))
        self.assertEqual(plan.total_cost, same.total_cost)

    def test_rejects_invalid_input(self):
        with self.assertRaises(ValueError):
            optimize(D(600), stops((100, "0")))
        with self.assertRaises(ValueError):
            optimize(D(600), [], initial_range_miles=D(501))


def exhaustive_cost(length: int, rows: list[tuple[int, int, int]], capacity: int) -> int | None:
    """Cheapest cost by trying every set of stops and every whole-unit purchase.

    Shares no logic with the optimizer. Whole units suffice because all distances are whole.
    """
    best: dict[tuple[int, int], int] = {}  # (station, fuel on arrival) -> cost
    nodes = sorted(rows, key=lambda row: (row[0], -row[1]))

    def leg(a, b):
        return a[2] + b[0] - a[0] + b[2]

    start, end = (0, 0, 0), (length, 0, 0)
    if length <= capacity:
        return 0
    for j, node in enumerate(nodes):
        if (left := capacity - leg(start, node)) >= 0:
            best[j, left] = 0
    answer = None
    for i, node in enumerate(nodes):
        for fuel in range(capacity + 1):
            cost = best.get((i, fuel))
            if cost is None:
                continue
            for bought in range(capacity - fuel + 1):
                total, tank = cost + bought * node[1], fuel + bought
                for j in range(i + 1, len(nodes)):
                    left = tank - leg(node, nodes[j])
                    if left >= 0 and total < best.get((j, left), total + 1):
                        best[j, left] = total
                if tank >= leg(node, end) and (answer is None or total < answer):
                    answer = total
    return answer


class OptimizerOracleTests(SimpleTestCase):
    def test_matches_exhaustive_search_on_random_routes(self):
        rng = random.Random(20241)
        feasible = infeasible = 0
        for _ in range(400):
            capacity = rng.randint(6, 14)
            length = rng.randint(capacity, capacity * 4)
            rows = [(rng.randint(0, length), rng.randint(1, 9), rng.choice([0, 0, 0, 1, 2]))
                    for _ in range(rng.randint(0, 9))]
            expected = exhaustive_cost(length, rows, capacity)
            with self.subTest(capacity=capacity, length=length, rows=rows):
                try:
                    plan = optimize(D(length), stops(*rows), D(capacity), D(1))
                except InfeasibleRoute:
                    self.assertIsNone(expected)
                    infeasible += 1
                    continue
                self.assertEqual(plan.total_cost, D(expected if expected is not None else -1))
                feasible += 1
        # Guard against a generator that only produces trivial cases.
        self.assertGreater(feasible, 100)
        self.assertGreater(infeasible, 50)

    def test_fuel_balance_holds_on_large_random_routes(self):
        rng = random.Random(7)
        for _ in range(20):
            length = D(rng.randint(900, 3000))
            rows = [(round(rng.uniform(0, float(length)), 3), round(rng.uniform(2.7, 4.5), 8),
                     round(rng.uniform(0, 8), 3)) for _ in range(300)]
            plan = optimize(length, stops(*rows))
            self.assertEqual(plan.gallons_purchased + 50 - plan.gallons_consumed,
                             plan.gallons_remaining)
            for purchase in plan.purchases:
                self.assertGreaterEqual(purchase.arrival_range_miles, 0)
                self.assertLessEqual(purchase.departure_range_miles, 500)
                self.assertGreater(purchase.gallons, 0)
