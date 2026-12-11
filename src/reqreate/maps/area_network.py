"""Adapt the saved service-area graphs to REQreate's network interface."""

import json
import math
from functools import lru_cache
from time import perf_counter

import networkx as nx
import numpy as np
import osmnx as ox
import pandas as pd
from shapely.geometry import Point, shape
from shapely.ops import nearest_points, transform
from pyproj import Geod, Transformer
from REQreate.network_class import Network

from utils.walking_distance import WalkingDistance
GEOD = Geod(ellps="WGS84")

class AreaNetwork(Network):
    """Route sampled OSM nodes directly on the saved directed drive graph."""

    # build_area_net attaches the precomputed stop-access distances.
    walking_distance: WalkingDistance
    vehicle_speed_mps: float
    radial_direction = (0, 360)

    def _get_random_coord(self, polygon, seed_coord):
        """Sample a seeded random point inside the given polygon."""
        min_lon, min_lat, max_lon, max_lat = polygon.bounds
        rng = np.random.default_rng(seed_coord)
        while True:
            point = Point(rng.uniform(min_lon, max_lon), rng.uniform(min_lat, max_lat))
            if polygon.contains(point):
                return point
    def radius_intersects_polygon(self, lon, lat, polygon, radius_m):
        """
        Fast check: can a circle of radius radius_m around (lon, lat)
        possibly intersect the polygon?
        """
        # quick distance rejection
        # maximum distance occurs on the boundary, usually at a vertex
        max_dist = 0.0
        for x, y in polygon.exterior.coords:
            _, _, dist = GEOD.inv(lon, lat, x, y)
            max_dist = max(max_dist, dist)
        if (max_dist < radius_m):
            return False
        return True
    def _get_random_coord_radius(self, lat, lon, radius, polygon, seed_coord):
        """Sample at a radius in metres inside the polygon, or return (-1, -1)."""
        # Check if the circle of radius intersects the polygon before sampling
        if not self.radius_intersects_polygon(lon, lat, polygon, radius):
            return Point(-1, -1)
        rng = np.random.default_rng(seed_coord)
        radius_km = float(np.asarray(radius).item()) / 1000
        start, span = self.radial_direction
        for _ in range(1000):
            bearing = rng.uniform(math.radians(start), math.radians(start + span))
            lat_start = math.radians(lat)
            lon_start = math.radians(lon)
            angular_distance = radius_km / 6378.1
            lat_end = math.asin(math.sin(lat_start) * math.cos(angular_distance)
                                + math.cos(lat_start) * math.sin(angular_distance) * math.cos(bearing))
            lon_end = lon_start + math.atan2(
                math.sin(bearing) * math.sin(angular_distance) * math.cos(lat_start),
                math.cos(angular_distance) - math.sin(lat_start) * math.sin(lat_end),
            )
            point = Point(math.degrees(lon_end), math.degrees(lat_end))
            if polygon.contains(point):
                return point
        return Point(-1, -1)

    @lru_cache(maxsize=1)
    def _return_estimated_distance_drive(self, org, dst):
        """Return directed driving metres, or -1 if no route exists."""
        try:
            return nx.shortest_path_length(self.G_drive, org, dst, weight="length")
        except nx.NetworkXNoPath:
            return -1

    def _return_estimated_travel_time_drive(self, org, dst):
        """Estimate driving seconds using the selected operation profile's speed."""
        return int(self._return_estimated_distance_drive(org, dst) / self.vehicle_speed_mps)


def build_area_net(area_path, stops, max_walking_distance_m):
    """Load the service area and graphs, then attach stop walking distances."""
    polygon = shape(json.loads(area_path.read_text(encoding="utf-8"))["geometry"])
    net = AreaNetwork(
        "Bus route service area",
        ox.load_graphml(area_path.with_name("drive.graphml")),
        ox.load_graphml(area_path.with_name("walk.graphml")),
        polygon, pd.DataFrame(),
    )
    if stops:
        net.walking_distance = WalkingDistance(net.G_walk, stops, max_walking_distance_m)
    return net
