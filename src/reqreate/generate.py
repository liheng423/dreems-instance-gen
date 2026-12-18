"""Generate raw REQreate demand within a saved service area.

REQreate samples request locations inside the GeoJSON and routes them on its
adjacent OSM graphs. Spatial and configured timetable-feasibility filters run
before the raw request pool is saved.
"""

import argparse
import json
from math import ceil
from pathlib import Path
import random
import sys
import tomllib

from tqdm import tqdm

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# import helper functions from modified reqreate functions
from src.reqreate.utils.helpers_generate import *
import osmnx as ox

import networkx as nx
import numpy as np
import pandas as pd
from scipy.stats import norm, uniform
from src.reqreate.utils.graph_utils import GraphNodeIndex

from maps.area_network import build_area_net
from filters.filters import (BASE_REQUEST_FILTERS, REQUEST_FILTERS,
                             build_stop_matrices, index_route_stop_pairs,
                             passes_filters, STOP_MATRIX_PATH_METHOD,
                             STOP_MATRIX_SCHEMA_VERSION,
                             request_has_min_driving_distance,
                             request_has_positive_travel_time,
                             select_bus_stops_by_combined_time)
from filters.route_schedule import index_route_departures
from maps.pois import load_pois, set_poi_zones
from adapters.pool_output import write_pool
from src.reqreate.operation.energy import consumption_kwh_per_km
from src.output_adapters import (DAR_OUTPUT_FIELDS, GRAPH_FILES, SFBS_OUTPUT_FIELDS,
                                 available_buslines, available_graphs, busline_dir,
                                 busline_path, create_request_dir, graph_dir, graph_path,
                                 write_json)


CFG_PATH = ROOT / "src/reqreate/request_gen.toml"
MAPS_CFG_PATH = ROOT / "src/reqreate/maps/map_config.toml"
FILTERS_PATH = ROOT / "src/reqreate/filters/filters.toml"
OPERATION_CFG_PATH = ROOT / "src/reqreate/operation/operation_profile.toml"
VEHICLE_CFG_PATH = ROOT / "src/reqreate/operation/veh_profile.toml"
DAY_END_S = 86399
DEBUG = False
def clock_seconds(value):
    """Parse a same-day HH:MM[:SS] clock time."""
    if not isinstance(value, str):
        raise ValueError("time must be HH:MM or HH:MM:SS")
    parts = value.split(":")
    if len(parts) not in (2, 3) or any(len(part) != 2 or not part.isascii()
                                     or not part.isdigit() for part in parts):
        raise ValueError("time must be HH:MM or HH:MM:SS")
    hour, minute = map(int, parts[:2])
    second = int(parts[2]) if len(parts) == 3 else 0
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError("time must be within one day (00:00–23:59:59)")
    return hour * 3600 + minute * 60 + second


def request_attributes(cfg, prebooked=False):
    """Build REQreate fields for the sampled request type and trip."""
    distributions = cfg["distributions"]
    enabled = cfg["request_filters"]
    return {
        "is_prebooked": {"type": "integer", "output_csv": True,
                         "pdf": [{"type": "uniform", "loc": int(prebooked), "scale": 0}]},
        "lt_dynamic": {"type": "integer", "time_unit": "s", "output_csv": False,
                       "pdf": [dict(distributions["lt_dynamic"])]},
        "lt_prebooked": {"type": "integer", "time_unit": "s", "output_csv": False,
                         "pdf": [dict(distributions["lt_prebooked"])]},
        "lead_time": {"type": "integer", "time_unit": "s",
                      "expression": "lt_prebooked if is_prebooked >= 0.5 else lt_dynamic"},
        "origin": {"type": "location"},
        "destination": {"type": "location"},
        "direct_distance": {"type": "integer", "length_unit": "m",
                            "expression": "dist_drive(origin,destination)",
                            "constraints": (["direct_distance >= min_distance"]
                                            if request_has_min_driving_distance in enabled else []),
                            "output_csv": True},
        "direct_travel_time": {"type": "integer", "time_unit": "s",
                               "expression": "dtt(origin,destination)",
                               "constraints": (["direct_travel_time > 0"]
                                               if request_has_positive_travel_time in enabled else [])},
    }


def expected_events(distribution, start_s, end_s):
    """Return the mean count for a configured event process."""
    if distribution["type"] != "poisson":
        raise ValueError("event-time distribution must be poisson")
    rate = distribution["rate_per_hour"]
    if rate < 0:
        raise ValueError("Poisson rate_per_hour must be nonnegative")
    return rate * (end_s - start_s) / 3600


def sample_arrivals(cfg):
    """Sample the configured dynamic arrivals and prebooked departures."""
    rng = np.random.default_rng(cfg["seed"])
    distributions = cfg["distributions"]
    prebooked_count = int(rng.poisson(expected_events(
        distributions["prebooked_earliest_departure"],
        cfg["demand_start_s"], cfg["simulation_end_s"])))
    dynamic_count = int(rng.poisson(expected_events(
        distributions["dynamic_order_place_time"],
        cfg["simulation_start_s"], cfg["simulation_end_s"])))
    prebooked = np.array([True] * prebooked_count + [False] * dynamic_count, dtype=bool)
    rng.shuffle(prebooked)
    count = len(prebooked)
    dynamic_ids = np.flatnonzero(~prebooked)
    prebooked_ids = np.flatnonzero(prebooked)
    times = np.zeros(count, dtype=int)
    times[dynamic_ids] = np.sort(rng.uniform(
        cfg["simulation_start_s"], cfg["simulation_end_s"], len(dynamic_ids)
    )).astype(int)
    times[prebooked_ids] = np.sort(rng.uniform(
        cfg["demand_start_s"], cfg["simulation_end_s"], len(prebooked_ids)
    )).astype(int)
    return prebooked, times


def sample_duration(distribution):
    """Sample a nonnegative whole-second duration from a uniform setting."""
    if distribution["type"] != "uniform" or distribution["loc"] < 0 or distribution["scale"] < 0:
        raise ValueError("time windows and service time need nonnegative uniform distributions")
    if distribution["scale"] == 0:
        return int(distribution["loc"])
    return int(random.uniform(distribution["loc"], distribution["loc"] + distribution["scale"]))


def set_request_times(req, prebooked, time, cfg):
    """Add booking time, permitted stop-service windows, and the arrival deadline."""
    if prebooked:
        req["earliest_departure"] = int(time)
        req["order_place_time"] = req["earliest_departure"] - req["lead_time"]
    else:
        req["order_place_time"] = int(time)
        req["earliest_departure"] = req["order_place_time"] + req["lead_time"]
    distributions = cfg["distributions"]
    req["service_time"] = sample_duration(distributions["service_time"])
    req["pickup_earliest"] = req["earliest_departure"]
    req["pickup_latest"] = req["pickup_earliest"] + sample_duration(distributions["pickup_timewindow"])
    dropoff_window = sample_duration(distributions["dropoff_timewindow"])
    if req["service_time"] > min(req["pickup_latest"] - req["pickup_earliest"], dropoff_window):
        raise ValueError("service time must fit within both stop time windows")
    max_ride_time = ceil(req["direct_travel_time"] * cfg["detour_factor"])
    req["dropoff_latest"] = req["pickup_latest"] + max_ride_time + req["service_time"]
    req["dropoff_earliest"] = req["dropoff_latest"] - dropoff_window
    req["latest_arrival"] = req["dropoff_latest"]


def enabled_filters(available, switches):
    """Return the available filters not switched off in filters.toml, in order."""
    names = [predicate.__name__ for predicate in available]
    unknown = sorted(set(switches) - set(names))
    if unknown:
        raise ValueError(f"unknown filters in filters.toml: {', '.join(unknown)}; "
                         f"choose from: {', '.join(names)}")
    if not all(isinstance(value, bool) for value in switches.values()):
        raise ValueError("filter switches must be true or false")
    return tuple(predicate for predicate in available if switches.get(predicate.__name__, True))


def load_config(task, busline_name=None):
    """Load the selected task's demand, operation, and filter settings."""
    if task not in ("DAR", "SFBS"):
        raise ValueError("task must be DAR or SFBS")
    if task == "SFBS" and not busline_name:
        raise ValueError("SFBS requires --busline")
    if task == "DAR" and busline_name:
        raise ValueError("DAR does not use --busline")
    cfg = tomllib.loads(CFG_PATH.read_text(encoding="utf-8"))
    if not isinstance(cfg.get("retry_if_filtered", False), bool):
        raise ValueError("retry_if_filtered must be true or false")
    cfg.update(tomllib.loads(MAPS_CFG_PATH.read_text(encoding="utf-8")))
    cfg["task"] = task
    operation_cfg = tomllib.loads(OPERATION_CFG_PATH.read_text(encoding="utf-8"))[task.lower()]["attribute"]
    cfg["vehicle_speed_mps"] = operation_cfg["vehicle_speed"]
    cfg["detour_factor"] = operation_cfg["detour_factor"]
    if cfg["detour_factor"] < 1:
        raise ValueError("detour_factor must be at least 1")
    filter_cfg = tomllib.loads(FILTERS_PATH.read_text(encoding="utf-8"))[task.lower()]
    cfg["request_filters"] = enabled_filters(
        REQUEST_FILTERS if task == "SFBS" else BASE_REQUEST_FILTERS, filter_cfg.get("enabled", {})
    )
    cfg["max_walking_distance_m"] = filter_cfg["max_walking_distance_m"]
    cfg["walking_speed_mps"] = filter_cfg["walking_speed_mps"]
    cfg["min_bus_coverage"] = filter_cfg.get("min_bus_coverage", 0.7)
    if (isinstance(cfg["min_bus_coverage"], bool)
            or not isinstance(cfg["min_bus_coverage"], (int, float))
            or not 0 <= cfg["min_bus_coverage"] <= 1):
        raise ValueError("min_bus_coverage must be a number between 0 and 1")
    cfg["parameters"] = list(filter_cfg["parameters"])
    cfg["busline_name"] = busline_name
    cfg["places"] = []
    if task == "SFBS":
        route_dir = busline_dir(busline_name)
        cfg["places"] = json.loads(busline_path("stops", route_dir).read_text(encoding="utf-8"))
    times = cfg["simulation"]
    start_s = clock_seconds(times["start"])
    end_s = clock_seconds(times["end"])
    demand_start_s = clock_seconds(times["demand_start"])
    if not 0 <= start_s < end_s <= DAY_END_S:
        raise ValueError("simulation start and end must be ordered within 00:00–23:59:59")
    if not start_s <= demand_start_s < end_s:
        raise ValueError("demand start must be within the simulation window before its end")
    cfg["simulation_start_s"] = start_s
    cfg["simulation_end_s"] = end_s
    cfg["demand_start_s"] = demand_start_s
    distributions = cfg["distributions"]
    expected_dynamic = expected_events(distributions["dynamic_order_place_time"], start_s, end_s)
    expected_prebooked = expected_events(distributions["prebooked_earliest_departure"],
                                         demand_start_s, end_s)
    cfg["requests"] = expected_dynamic + expected_prebooked
    cfg["prebooked_probability"] = (expected_prebooked / cfg["requests"]
                                    if cfg["requests"] else 0)
    cfg["attributes"] = request_attributes(cfg)
    cfg["prebooked_attributes"] = request_attributes(cfg, prebooked=True)
    return cfg


def read_cached_stop_matrix(path, stop_ids, value_name, vehicle_speed_mps):
    """Return a current, square stop matrix, or None when missing/stale/invalid."""
    try:
        matrix = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    values = matrix.get(value_name)
    metadata = matrix.get("metadata", {})
    if (matrix.get("schema_version") != STOP_MATRIX_SCHEMA_VERSION
            or matrix.get("stop_ids") != stop_ids
            or metadata.get("method") != STOP_MATRIX_PATH_METHOD
            or metadata.get("vehicle_speed_mps") != vehicle_speed_mps
            or not isinstance(values, list) or len(values) != len(stop_ids)
            or any(not isinstance(row, list) or len(row) != len(stop_ids) for row in values)):
        return None
    return matrix


def get_or_create_stop_matrices(graph, businfo, places, route_directory, vehicle_speed_mps):
    """Load current stop matrices or calculate and save missing/stale ones."""
    distance_path = busline_path("distance_matrix", route_directory)
    time_path = busline_path("time_matrix", route_directory)
    stop_ids = sorted(
        {str(stop["stop_id"]) for stop in businfo["stops"]}
        | {stop["name"].removeprefix("Stop_") for stop in places}
    )
    distance_matrix = read_cached_stop_matrix(
        distance_path, stop_ids, "distances_m", vehicle_speed_mps
    )
    time_matrix = read_cached_stop_matrix(
        time_path, stop_ids, "times_s", vehicle_speed_mps
    )
    if distance_matrix is None or time_matrix is None:
        new_distance_matrix, new_time_matrix = build_stop_matrices(
            graph, businfo, places, vehicle_speed_mps
        )
        if distance_matrix is None:
            distance_matrix = new_distance_matrix
            write_json(distance_path, distance_matrix)
        if time_matrix is None:
            time_matrix = new_time_matrix
            write_json(time_path, time_matrix)
    return distance_matrix, time_matrix


def matrix_lookup(matrix, value_name):
    """Map a stop-ID-ordered square matrix to origin/destination lookups."""
    stop_ids = matrix["stop_ids"]
    return {
        (origin, destination): value
        for row, origin in enumerate(stop_ids)
        for column, destination in enumerate(stop_ids)
        if (value := matrix[value_name][row][column]) is not None
    }


def prepare_network(cfg, area_path, poi_path):
    """Load graphs, route matrices, and POI sampling zones."""
    direction = cfg["distributions"]["radial_direction"]
    start, span = direction["loc"], direction["scale"]
    if direction["type"] != "uniform" or not (0 <= start < 360 and 0 <= span <= 360):
        raise ValueError("radial_direction must be uniform with 0 <= loc < 360 and 0 <= scale <= 360")
    net = build_area_net(area_path, cfg["places"], cfg["max_walking_distance_m"])
    net.vehicle_speed_mps = cfg["vehicle_speed_mps"]
    net.radial_direction = start, span
    if cfg["task"] == "SFBS":
        route_directory = busline_dir(cfg["busline_name"])
        businfo = json.loads(
            busline_path("businfo", route_directory).read_text(encoding="utf-8")
        )
        net.route_departures = index_route_departures(businfo)
        distance_matrix, time_matrix = get_or_create_stop_matrices(
            net.G_drive, businfo, cfg["places"], route_directory,
            cfg["vehicle_speed_mps"],
        )
        net.stop_distances = matrix_lookup(distance_matrix, "distances_m")
        net.route_driving_times = matrix_lookup(time_matrix, "times_s")
        net.route_stop_pairs = index_route_stop_pairs(businfo)
    pois = load_pois(poi_path)
    set_poi_zones(net, pois, cfg["method_pois"]["cell_size_m"])
    return net


def request_graph(attributes):
    """Give REQreate the fields and polygon location sampling it expects."""
    graph = nx.DiGraph()
    for name, attr in attributes.items():
        graph.add_node(name, **attr)
    graph.nodes["origin"]["subset_zones"] = False
    graph.nodes["destination"]["subset_zones"] = False
    return graph


def generate_candidates(cfg, net, profile=False):
    if not profile:
        return generate_candidates_unprofiled(cfg, net)
    else:
        import cProfile
        import pstats
        import io
        profiler = cProfile.Profile()
        profiler.enable()

        try:
            return generate_candidates_unprofiled(cfg, net)
        finally:
            profiler.disable()

            s = io.StringIO()
            stats = pstats.Stats(profiler, stream=s)
            stats.sort_stats("cumulative")
            stats.print_stats(20)  # top 20 functions

            print("\n=== PROFILING SUMMARY ===")
            print(s.getvalue())

def generate_candidates_unprofiled(cfg, net):
    """Sample request times and let REQreate fill in each trip."""
    params = {param["name"]: dict(param) for param in cfg["parameters"]}
    pdf = cfg["distributions"]["radial_distance"]
    distance_sampler = {"uniform": uniform, "normal": norm}.get(pdf["type"])
    if distance_sampler is None:
        raise ValueError("radial_distance distribution must be uniform or normal")
    graphs = {False: request_graph(cfg["attributes"]),
              True: request_graph(cfg["prebooked_attributes"])}

    np.random.seed(cfg["seed"])
    random.seed(cfg["seed"])
    prebooked_flags, times = sample_arrivals(cfg)
    count = len(prebooked_flags)
    retry = cfg.get("retry_if_filtered", False)
    attempts = 0
    reqs = {}

    # Use GraphNodeIndex to speed up nearest node lookups for both graphs and to avoid graph recomputation for each request
    walk_finder = GraphNodeIndex(net.G_walk)
    drive_finder = GraphNodeIndex(net.G_drive)


    for req_idx, prebooked in enumerate(prebooked_flags):
        graph = graphs[bool(prebooked)]
        for attempt in range(1000 if retry else 1):
            attempts += 1
            distance = distance_sampler.rvs(loc=pdf["loc"], scale=pdf["scale"])
            req = generate_req(
                graph, net, list(graph.nodes), params, req_idx, True, distance,
                "origin", "destination", pdf["type"], pdf["loc"], pdf["scale"], None,
                [], 0, [], count, pd.DataFrame(), walk_finder, drive_finder
            )
            time = times[req_idx]
            if attempt:
                start = cfg["demand_start_s"] if prebooked else cfg["simulation_start_s"]
                time = int(np.random.uniform(start, cfg["simulation_end_s"]))
            set_request_times(req, bool(prebooked), time, cfg)
            candidate = {str(req_idx): req}
            if not retry or filter_requests(cfg, net, candidate):
                reqs.update(candidate)
                break
        else:
            raise RuntimeError(f"Could not find a valid request for ID {req_idx} after 1000 attempts")
    cfg["generated_candidate_count"] = attempts
    return reqs


def filter_requests(cfg, net, reqs):
    """Keep feasible trips and attach the best route stop pair when available."""
    reqs = {
        req_id: req for req_id, req in reqs.items()
        if cfg["demand_start_s"] <= req["earliest_departure"] <= cfg["simulation_end_s"]
        and req["latest_arrival"] <= cfg["simulation_end_s"]
        and (not req["is_prebooked"] or req["order_place_time"] < cfg["simulation_start_s"])
        and passes_filters(req, cfg["request_filters"], net, cfg)
    }
    if cfg["task"] == "SFBS":
        stops = {stop["name"].removeprefix("Stop_"): stop for stop in cfg["places"]}
        for req in reqs.values():
            selected_stops = select_bus_stops_by_combined_time(req, net, cfg)
            if selected_stops is None:
                continue
            req.update(selected_stops)
            for role in ("boarding", "alighting"):
                stop = stops[req[f"{role}_stop_id"]]
                req[f"{role}_stop_point"] = [stop["lat"], stop["lon"]]
    return reqs


def generate(cfg, area_path, poi_path):
    """Generate, filter, and annotate requests for the selected service area."""
    net = prepare_network(cfg, area_path, poi_path)
    reqs = generate_candidates(cfg, net)
    if not cfg.get("retry_if_filtered", False):
        reqs = filter_requests(cfg, net, reqs)
    operation = tomllib.loads(OPERATION_CFG_PATH.read_text(encoding="utf-8"))[cfg["task"].lower()]["attribute"]
    profiles = tomllib.loads(VEHICLE_CFG_PATH.read_text(encoding="utf-8"))["profiles"]
    energy_rate = consumption_kwh_per_km({"scenario": operation, "profiles": profiles})
    fields = SFBS_OUTPUT_FIELDS if cfg["task"] == "SFBS" else DAR_OUTPUT_FIELDS
    for req in reqs.values():
        for role in ("origin", "destination"):
            node = req.get(f"{role}node_drive")
            if node is not None:
                point = net.G_drive.nodes[node]
                req[f"{role}_drive_point"] = [point["y"], point["x"]]
        if "direct_distance" in req:
            req["energy_kwh"] = req["direct_distance"] / 1000 * energy_rate
        if not DEBUG:
            for key in list(req):
                if key not in fields:
                    del req[key]
    return {"num_data:": len(reqs), "requests": reqs}


def main():
    """Generate a DAR or SFBS request instance on the selected map."""
    global DEBUG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=("DAR", "SFBS"))
    parser.add_argument("--map", required=True, help="Saved service-area map name")
    parser.add_argument("--busline", help="Required for SFBS; unavailable for DAR")
    parser.add_argument("--debug", action="store_true", help="Include both sampled lead-time fields")
    parser.add_argument("--seed", type=int, help="Override the seed in request_gen.toml")
    args = parser.parse_args()
    if args.task == "SFBS" and not args.busline:
        parser.error("SFBS requires --busline")
    if args.task == "DAR" and args.busline:
        parser.error("DAR does not use --busline")
    DEBUG = args.debug
    graph_names = available_graphs()
    if args.map not in graph_names:
        area_dir = graph_dir(args.map)
        if area_dir.is_dir():
            missing = [graph_path(name, area_dir).name for name in GRAPH_FILES
                       if not graph_path(name, area_dir).is_file()]
            parser.error(f"Map {args.map!r} is missing {', '.join(missing)}; save it with select-area")
        parser.error(f"Map {args.map!r} is unavailable; choose from: {', '.join(graph_names)}")
    if args.task == "SFBS":
        busline_names = available_buslines()
        if args.busline not in busline_names:
            parser.error(f"Busline {args.busline!r} is unavailable; choose from: {', '.join(busline_names)}")
    graph_name = args.map
    busline_name = args.busline
    try:
        cfg = load_config(args.task, busline_name)
    except ValueError as exc:
        parser.error(str(exc))
    if args.seed is not None:
        cfg["seed"] = args.seed
    cfg["debug"] = args.debug
    area_dir = graph_dir(graph_name)
    area_path = graph_path("area", area_dir)
    poi_path = graph_path("pois", area_dir)
    pool = generate(cfg, area_path, poi_path)
    instance_dir = create_request_dir(cfg["task"], graph_name)
    pool_path = write_pool(cfg, busline_name, graph_name, instance_dir, pool)
    print(f"Wrote {len(pool['requests'])} REQreate requests to {pool_path}")


if __name__ == "__main__":
    main()
