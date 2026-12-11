"""Shared filter contract and predicates for POIs and generated requests."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from math import ceil, isfinite
from typing import TYPE_CHECKING, Protocol

import networkx as nx
import osmnx as ox
from shapely.geometry import Point

from utils.graph_utils import GraphNodeIndex

METERS_PER_KILOMETER = 1000
SECONDS_PER_HOUR = 3600
WALKING_SPEED_KMH = 4
DEFAULT_BUS_SPEED_KMH = 30
WALKING_SPEED_MPS = WALKING_SPEED_KMH * METERS_PER_KILOMETER / SECONDS_PER_HOUR
DEFAULT_BUS_SPEED_MPS = DEFAULT_BUS_SPEED_KMH * METERS_PER_KILOMETER / SECONDS_PER_HOUR
STOP_MATRIX_SCHEMA_VERSION = 2
STOP_MATRIX_PATH_METHOD = "fastest-time path between each stop pair"

if TYPE_CHECKING:
    from maps.area_network import AreaNetwork


class CandidateFilter[Candidate](Protocol):
    """Return True to retain a candidate; do not mutate the candidate or context."""

    def __call__(self, candidate: Candidate, net: AreaNetwork, cfg: dict) -> bool:
        """Return True when the candidate should be retained."""
        ...


def passes_filters[Candidate](candidate: Candidate, filters: Iterable[CandidateFilter[Candidate]],
                              net: AreaNetwork, cfg: dict) -> bool:
    """Return True if every filter accepts the candidate, in order."""
    return all(predicate(candidate, net, cfg) for predicate in filters)


def maxspeed_mps(value):
    """Parse an OSM maxspeed value, defaulting to 30 km/h when unavailable."""
    if isinstance(value, (list, tuple)):
        value = next((item for item in value if item is not None), None)
    try:
        parts = str(value).strip().lower().split()
        speed_kmh = float(parts[0].split(";")[0])
        if parts[1:2] in (["mph"], ["mi/h"]):
            speed_kmh *= 1.609344
        if not isfinite(speed_kmh) or speed_kmh <= 0:
            raise ValueError
    except (IndexError, TypeError, ValueError):
        return DEFAULT_BUS_SPEED_MPS
    return speed_kmh * METERS_PER_KILOMETER / SECONDS_PER_HOUR


def edge_driving_time_s(edge):
    """Return travel time for one edge using its speed limit or fallback."""
    return edge["length"] / maxspeed_mps(edge.get("maxspeed"))


def fastest_edge(graph, origin, destination):
    """Return the fastest parallel edge, if the graph has parallel edges."""
    edges = graph.get_edge_data(origin, destination)
    if graph.is_multigraph():
        return min(edges.values(), key=edge_driving_time_s)
    return edges


def edge_time_weight(graph):
    """Build a Dijkstra weight function that handles parallel edges."""
    def weight(_origin, _destination, edges):
        options = edges.values() if graph.is_multigraph() else (edges,)
        return min(map(edge_driving_time_s, options))
    return weight


def path_driving_metrics(graph, path):
    """Return distance and travel time along the chosen node path."""
    distance_m = 0
    travel_time_s = 0
    for start, end in zip(path, path[1:]):
        edge = fastest_edge(graph, start, end)
        distance_m += edge["length"]
        travel_time_s += edge_driving_time_s(edge)
    return distance_m, travel_time_s


def build_stop_matrices(graph, businfo, places):
    """Build direct all-pairs road-distance and travel-time matrices for bus stops."""
    stop_locations = {
        str(stop["stop_id"]): (stop["stop_lat"], stop["stop_lon"])
        for stop in businfo["stops"]
    }
    stop_locations.update({
        stop["name"].removeprefix("Stop_"): (stop["lat"], stop["lon"])
        for stop in places
    })
    node_index = GraphNodeIndex(graph)
    stop_nodes = {
        stop_id: node_index.nearest(*location)["node_id"]
        for stop_id, location in stop_locations.items()
    }
    stop_ids = sorted(stop_locations)
    distances_m = [[None] * len(stop_ids) for _ in stop_ids]
    times_s = [[None] * len(stop_ids) for _ in stop_ids]
    time_weight = edge_time_weight(graph)
    for row, origin_stop_id in enumerate(stop_ids):
        origin_node = stop_nodes[origin_stop_id]
        try:
            times, paths = nx.single_source_dijkstra(graph, origin_node, weight=time_weight)
        except nx.NodeNotFound:
            continue
        for column, destination_stop_id in enumerate(stop_ids):
            destination_node = stop_nodes[destination_stop_id]
            if origin_node == destination_node:
                start_lat, start_lon = stop_locations[origin_stop_id]
                end_lat, end_lon = stop_locations[destination_stop_id]
                distance = ox.distance.great_circle(start_lat, start_lon, end_lat, end_lon)
                travel_time = distance / DEFAULT_BUS_SPEED_MPS
            elif destination_node in paths:
                distance, travel_time = path_driving_metrics(graph, paths[destination_node])
            else:
                continue
            distances_m[row][column] = distance
            times_s[row][column] = travel_time
    metadata = {
        "source": "saved directed drive graph",
        "method": STOP_MATRIX_PATH_METHOD,
    }
    distance_matrix = {
        "schema_version": STOP_MATRIX_SCHEMA_VERSION,
        "stop_ids": stop_ids, "distances_m": distances_m,
        "metadata": metadata | {"units": "metres"},
    }
    time_matrix = {
        "schema_version": STOP_MATRIX_SCHEMA_VERSION,
        "stop_ids": stop_ids, "times_s": times_s,
        "metadata": metadata | {
            "units": "seconds",
            "maxspeed_fallback_kmh": DEFAULT_BUS_SPEED_KMH,
        },
    }
    return distance_matrix, time_matrix


def index_route_stop_pairs(businfo):
    """Return ordered stop pairs that occur forward in any route pattern."""
    pairs = set()
    for pattern in businfo["patterns"]:
        stop_ids = [str(stop_id) for stop_id in
                    (pattern.get("selected_stop_ids") or pattern["stop_ids"])]
        pairs.update((origin, destination)
                     for index, origin in enumerate(stop_ids[:-1])
                     for destination in stop_ids[index + 1:])
    return pairs


def request_within_area(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a request when both endpoints lie inside the service area."""
    return all(net.polygon.contains(Point(req[name][1], req[name][0]))
               for name in ("origin", "destination"))


def request_has_min_driving_distance(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a request meeting the configured minimum driving distance."""
    min_distance_m = next(param["value"] for param in cfg["parameters"]
                          if param["name"] == "min_distance")
    return req["direct_distance"] >= min_distance_m


def request_has_positive_travel_time(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a request with a positive estimated driving time."""
    return req["direct_travel_time"] > 0


def request_within_walking_distance(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a request when both endpoints can walk to a bus stop."""
    return all(net.walking_distance.within_limit(Point(req[name][1], req[name][0]))
               for name in ("origin", "destination"))


def request_not_walk_dominated(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a trip only if its direct walk exceeds its combined stop access walks."""
    origin = Point(req["origin"][1], req["origin"][0])
    destination = Point(req["destination"][1], req["destination"][0])
    access_distance = (net.walking_distance.distance_to_nearest_stop(origin)
                       + net.walking_distance.distance_to_nearest_stop(destination))
    return not net.walking_distance.direct_distance_within(
        origin, destination, access_distance
    )


def best_bus_stop_pair(req: dict, net: AreaNetwork) -> dict | None:
    """Return the fastest accessible ordered stop pair, regardless of coverage."""
    if req["direct_distance"] <= 0:
        return None
    origin = Point(req["origin"][1], req["origin"][0])
    destination = Point(req["destination"][1], req["destination"][0])
    origin_stops = net.walking_distance.accessible_stops(origin)
    destination_stops = net.walking_distance.accessible_stops(destination)
    best_time_s = None
    selected_stops = None
    for origin_stop_id, origin_distance in origin_stops.items():
        for destination_stop_id, destination_distance in destination_stops.items():
            pair = origin_stop_id, destination_stop_id
            if pair not in net.route_stop_pairs:
                continue
            route_time_s = net.route_driving_times.get(pair)
            if route_time_s is None:
                continue
            combined_time_s = ((origin_distance + destination_distance) / WALKING_SPEED_MPS
                               + route_time_s)
            if best_time_s is None or combined_time_s < best_time_s:
                best_time_s = combined_time_s
                selected_stops = {
                    "boarding_stop_id": origin_stop_id,
                    "alighting_stop_id": destination_stop_id,
                    "boarding_walk_distance_m": origin_distance,
                    "alighting_walk_distance_m": destination_distance,
                }
    return selected_stops


def request_has_min_bus_coverage(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Check bus coverage only after choosing the fastest stop pair."""
    selected_stops = best_bus_stop_pair(req, net)
    if selected_stops is None or req["direct_distance"] <= 0:
        return False
    pair = selected_stops["boarding_stop_id"], selected_stops["alighting_stop_id"]
    bus_distance = net.stop_distances.get(pair)
    return (bus_distance is not None
            and bus_distance / req["direct_distance"] >= cfg["min_bus_coverage"])


def select_scheduled_bus_stops(req: dict, net: AreaNetwork, cfg: dict) -> dict | None:
    """Return the feasible stop pair with least walking, then earliest arrival."""
    origin = Point(req["origin"][1], req["origin"][0])
    destination = Point(req["destination"][1], req["destination"][0])
    origin_stops = net.walking_distance.accessible_stops(origin)
    destination_stops = net.walking_distance.accessible_stops(destination)
    walking_speed = cfg["walking_speed_mps"]
    best_key = None
    selected_stops = None
    for origin_stop_id, origin_distance in origin_stops.items():
        earliest_boarding = ceil(req["earliest_departure"] + origin_distance / walking_speed)
        for destination_stop_id, destination_distance in destination_stops.items():
            latest_alighting = req["latest_arrival"] - destination_distance / walking_speed
            departures = net.route_departures.get((origin_stop_id, destination_stop_id), ())
            for departure, arrival in departures[bisect_left(departures, (earliest_boarding, -1)):]:
                if departure > latest_alighting:
                    break
                if arrival <= latest_alighting:
                    key = (origin_distance + destination_distance, arrival, departure,
                           origin_stop_id, destination_stop_id)
                    if best_key is None or key < best_key:
                        best_key = key
                        selected_stops = {
                            "boarding_stop_id": origin_stop_id,
                            "alighting_stop_id": destination_stop_id,
                            "boarding_walk_distance_m": origin_distance,
                            "alighting_walk_distance_m": destination_distance,
                        }
    return selected_stops


def select_bus_stops_by_combined_time(req: dict, net: AreaNetwork, cfg: dict) -> dict | None:
    """Choose an ordered stop pair minimizing walk and bus travel time."""
    origin = Point(req["origin"][1], req["origin"][0])
    destination = Point(req["destination"][1], req["destination"][0])
    origin_stops = net.walking_distance.accessible_stops(origin)
    destination_stops = net.walking_distance.accessible_stops(destination)
    selected_stops = best_bus_stop_pair(req, net)
    if selected_stops is None:
        nearest_origin = min(origin_stops.items(), key=lambda item: item[1], default=None)
        nearest_destination = min(destination_stops.items(), key=lambda item: item[1], default=None)
        if nearest_origin is not None and nearest_destination is not None:
            selected_stops = {
                "boarding_stop_id": nearest_origin[0],
                "alighting_stop_id": nearest_destination[0],
                "boarding_walk_distance_m": nearest_origin[1],
                "alighting_walk_distance_m": nearest_destination[1],
            }
    return selected_stops


def request_has_feasible_scheduled_bus(req: dict, net: AreaNetwork, cfg: dict) -> bool:
    """Accept a request with a bus trip meeting its boarding and arrival times."""
    return select_scheduled_bus_stops(req, net, cfg) is not None


BASE_REQUEST_FILTERS = (
    request_within_area,
    request_has_min_driving_distance,
    request_has_positive_travel_time,
)
BUS_REQUEST_FILTERS = (
    request_within_walking_distance,
    request_not_walk_dominated,
    request_has_min_bus_coverage,
    request_has_feasible_scheduled_bus,
)
REQUEST_FILTERS = BASE_REQUEST_FILTERS + BUS_REQUEST_FILTERS
