"""Check the shared filter interface and each request retention rule."""

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from shapely.geometry import box
import networkx as nx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/reqreate"))
from filters.filters import (BASE_REQUEST_FILTERS, BUS_REQUEST_FILTERS,
                             REQUEST_FILTERS, build_stop_matrices,
                             index_route_stop_pairs,
                             maxspeed_mps,
                             best_bus_stop_pair, passes_filters, request_has_min_bus_coverage,
                             select_bus_stops_by_combined_time,
                             select_scheduled_bus_stops)
from filters.route_schedule import index_route_departures


def main():
    walking_distance = SimpleNamespace(
        within_limit=Mock(return_value=True),
        distance_to_nearest_stop=Mock(return_value=100),
        direct_distance_within=Mock(return_value=False),
        accessible_stops=Mock(side_effect=lambda point: {"A": 100} if point.x == 0.5
                              else {"B": 100}),
    )
    net = SimpleNamespace(
        polygon=box(0, 0, 2, 2), walking_distance=walking_distance,
        route_departures={("A", "B"): [(600, 900)]},
        route_stop_pairs={("A", "B")}, route_driving_times={("A", "B"): 90},
        stop_distances={("A", "B"): 70},
    )
    cfg = {"parameters": [{"name": "min_distance", "value": 100}],
           "min_bus_coverage": 0.7,
           "walking_speed_mps": 1.0}
    req = {"origin": [0.5, 0.5], "destination": [1.5, 1.5],
           "direct_distance": 100, "direct_travel_time": 1,
           "earliest_departure": 400, "latest_arrival": 1000}
    assert passes_filters(req, REQUEST_FILTERS, net, cfg)
    assert REQUEST_FILTERS == BASE_REQUEST_FILTERS + BUS_REQUEST_FILTERS
    assert request_has_min_bus_coverage(req, net, cfg)
    assert not request_has_min_bus_coverage(req, net, cfg | {"min_bus_coverage": 0.71})
    assert select_scheduled_bus_stops(req, net, cfg) == {
        "boarding_stop_id": "A", "alighting_stop_id": "B",
        "boarding_walk_distance_m": 100, "alighting_walk_distance_m": 100,
    }

    route_graph = nx.MultiDiGraph()
    route_graph.add_node(1, x=0.0, y=0.0)
    route_graph.add_node(2, x=0.01, y=0.0)
    route_graph.add_node(3, x=0.02, y=0.0)
    route_graph.add_node(4, x=0.03, y=0.0)
    route_graph.add_edge(1, 2, length=1000)
    route_graph.add_edge(2, 3, length=2000, maxspeed="60")
    route_graph.add_edge(4, 3, length=3000, maxspeed="120")
    route_graph.add_edge(1, 4, length=500, maxspeed="30")
    businfo = {
        "stops": [
            {"stop_id": "A", "stop_lat": 0.0, "stop_lon": 0.0},
            {"stop_id": "B", "stop_lat": 0.0, "stop_lon": 0.01},
            {"stop_id": "C", "stop_lat": 0.0, "stop_lon": 0.02},
            {"stop_id": "D", "stop_lat": 0.0, "stop_lon": 0.03},
        ],
        "patterns": [{"stop_ids": ["A", "B", "C", "D"]}],
    }
    distance_matrix, time_matrix = build_stop_matrices(route_graph, businfo, [])
    stop_positions = {stop_id: index for index, stop_id in enumerate(distance_matrix["stop_ids"])}
    assert distance_matrix["distances_m"][stop_positions["A"]][stop_positions["D"]] == 500
    assert abs(time_matrix["times_s"][stop_positions["A"]][stop_positions["D"]] - 60) < 1e-9
    assert distance_matrix["distances_m"][stop_positions["A"]][stop_positions["C"]] == 3500
    assert abs(time_matrix["times_s"][stop_positions["A"]][stop_positions["C"]] - 150) < 1e-9
    assert distance_matrix["distances_m"][stop_positions["C"]][stop_positions["D"]] is None
    assert distance_matrix["distances_m"][stop_positions["D"]][stop_positions["C"]] == 3000
    assert index_route_stop_pairs(businfo) == {
        (origin, destination)
        for index, origin in enumerate(("A", "B", "C", "D")[:-1])
        for destination in ("A", "B", "C", "D")[index + 1:]
    }
    assert maxspeed_mps("50") == 50 * 1000 / 3600
    assert maxspeed_mps(None) == 30 * 1000 / 3600
    assert maxspeed_mps("50 mph") == 50 * 1.609344 * 1000 / 3600

    access = SimpleNamespace(accessible_stops=Mock(side_effect=lambda point:
        {"A": 150, "C": 50} if point.x == 0.5 else {"B": 150, "D": 50}))
    time_net = SimpleNamespace(walking_distance=access, stop_distances={
        ("A", "B"): 100, ("A", "D"): 5000,
        ("C", "B"): 5000, ("C", "D"): 500,
    }, route_stop_pairs={
        ("A", "B"), ("A", "D"), ("C", "D")
    }, route_driving_times={
        ("A", "B"): 1000, ("A", "D"): 5000,
        ("C", "B"): 5000, ("C", "D"): 200,
    })
    assert select_bus_stops_by_combined_time(req, time_net, {}) == {
        "boarding_stop_id": "C", "alighting_stop_id": "D",
        "boarding_walk_distance_m": 50, "alighting_walk_distance_m": 50,
    }

    coverage_net = SimpleNamespace(walking_distance=access, route_stop_pairs={
        ("A", "B"), ("C", "D")
    }, stop_distances={("A", "B"): 60, ("C", "D"): 90},
       route_driving_times={("A", "B"): 10, ("C", "D"): 300})
    assert best_bus_stop_pair(req, coverage_net)["boarding_stop_id"] == "A"
    assert not request_has_min_bus_coverage(req, coverage_net, {"min_bus_coverage": 0.7})
    assert select_bus_stops_by_combined_time(req, coverage_net, {})["boarding_stop_id"] == "A"

    time_net.route_driving_times = {}
    assert select_bus_stops_by_combined_time(req, time_net, {}) == {
        "boarding_stop_id": "C", "alighting_stop_id": "D",
        "boarding_walk_distance_m": 50, "alighting_walk_distance_m": 50,
    }

    for change in ({"origin": [3, 3]}, {"direct_distance": 99},
                   {"direct_travel_time": 0}):
        assert not passes_filters(req | change, REQUEST_FILTERS, net, cfg)
    walking_distance.within_limit.return_value = False
    assert not passes_filters(req, REQUEST_FILTERS, net, cfg)
    assert passes_filters(req, BASE_REQUEST_FILTERS, net, cfg)
    walking_distance.within_limit.return_value = True
    walking_distance.direct_distance_within.return_value = True
    assert not passes_filters(req, REQUEST_FILTERS, net, cfg)
    walking_distance.direct_distance_within.return_value = False
    net.route_departures = {("B", "A"): [(600, 900)]}
    assert not passes_filters(req, REQUEST_FILTERS, net, cfg)
    net.route_departures = {("A", "B"): [(499, 900)]}
    assert not passes_filters(req, REQUEST_FILTERS, net, cfg)
    net.route_departures = {("A", "B"): [(600, 901)]}
    assert not passes_filters(req, REQUEST_FILTERS, net, cfg)

    walking_distance.accessible_stops.side_effect = (
        lambda point: {"A": 100, "C": 50} if point.x == 0.5 else {"B": 100, "D": 50}
    )
    net.route_departures = {("A", "B"): [(600, 900)],
                            ("C", "D"): [(600, 900)]}
    assert select_scheduled_bus_stops(req, net, cfg) == {
        "boarding_stop_id": "C", "alighting_stop_id": "D",
        "boarding_walk_distance_m": 50, "alighting_walk_distance_m": 50,
    }

    schedule = {"patterns": [{"trips": [{"stop_times": [
        {"stop_id": "A", "departure_seconds": 600, "pickup_type": "0"},
        {"stop_id": "B", "arrival_time": "0:15:00", "pickup_type": "0",
         "drop_off_type": "0"},
    ]}]}]}
    assert index_route_departures(schedule) == {("A", "B"): [(600, 900)]}

    assert not passes_filters(req, REQUEST_FILTERS + (lambda candidate, net, cfg: False,),
                              net, cfg)
    print("Validated REQreate filter predicates and extension point")


if __name__ == "__main__":
    main()
