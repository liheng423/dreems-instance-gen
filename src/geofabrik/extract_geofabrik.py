from pathlib import Path
import argparse
import tomllib
from pyrosm import OSM

ROOT = Path(__file__).resolve().parents[2]

MAPS_CFG_PATH = ROOT / "src/reqreate/maps/map_config.toml"
PAGE_PATH = ROOT / "src/crawler/service_area/service_area.html"

def extract_geofabrik(country="belgium"):
    """
    Extract drive network, walk network, and POIs from a Geofabrik
    OSM extract and cache them as parquet files.
    """

    print(f"Searching for {country} Geofabrik extract...")
    DOWNLOAD_DIR = ROOT / "geofabrik_downloads/osm_files"
    matches = sorted(
        DOWNLOAD_DIR.glob(f"{country}-*.osm.pbf")
    )
    if not matches:
        raise FileNotFoundError(f"No {country} OSM file found in {DOWNLOAD_DIR}")
    country_OSM = matches[-1]
    print(f"Using {country} OSM extract: {country_OSM}")

    OUT_DIR = ROOT / "geofabrik_downloads/extracted_networks"
    OUT_DIR.mkdir(exist_ok=True)
    
    print(f"Saving extracted data to: {OUT_DIR}")

    map_config = tomllib.loads(MAPS_CFG_PATH.read_text(encoding="utf-8"))
    tags = map_config["poi_tags"]

    print("Loading OSM extract...")
    osm= OSM(country_OSM)

    print(f"Extracting {country} driving network...")
    drive_nodes, drive_edges = osm.get_network(network_type="driving",nodes=True)

    print(f"Found {len(drive_edges):,} driving edges and {len(drive_nodes)} driving nodes")

    print(f"Extracting {country} walking network...")
    walk_nodes, walk_edges = osm.get_network(network_type="walking",nodes=True)
    print(f"Found {len(walk_edges):,} walking edges and {len(walk_nodes)} walking nodes")

    print(f"Extracting {country} points of interest (POIs)...")
    pois = osm.get_pois(custom_filter=tags)
    print(f"Found {len(pois):,} POIs")

    for gdf in [drive_edges, walk_edges,pois]:
        bounds = gdf.bounds
        gdf["bbox_xmin"] = bounds.minx
        gdf["bbox_ymin"] = bounds.miny
        gdf["bbox_xmax"] = bounds.maxx
        gdf["bbox_ymax"] = bounds.maxy

    print(f"Adding bbox columns to drive_edges, walk_edges, and pois")

    for gdf in [drive_nodes, walk_nodes]:
        gdf["x"]=gdf.geometry.x
        gdf["y"]=gdf.geometry.y

    print(f"Adding x and y columns to drive_nodes, walk_nodes, and pois")
    

    drive_edge_path = OUT_DIR / f"{country}_drive_edges.parquet"
    drive_node_path = OUT_DIR / f"{country}_drive_nodes.parquet"
    walk_edge_path = OUT_DIR / f"{country}_walk_edges.parquet"
    walk_node_path = OUT_DIR / f"{country}_walk_nodes.parquet"
    poi_path = OUT_DIR / f"{country}_pois.parquet"

    print(f"Saving driving network to {drive_edge_path} and {drive_node_path}")
    drive_edges.to_parquet(drive_edge_path)
    drive_nodes.to_parquet(drive_node_path)

    print(f"Saving walking network to {walk_edge_path} and {walk_node_path}")
    walk_edges.to_parquet(walk_edge_path)
    walk_nodes.to_parquet(walk_node_path)

    print(f"Saving pois to {poi_path}")
    pois.to_parquet(OUT_DIR / f"{country}_pois.parquet")


def main():

    parser = argparse.ArgumentParser(
        description="Extract networks and POIs from a Geofabrik OSM file."
    )

    parser.add_argument(
        "--country",
        default="belgium",
        help="Country name matching the Geofabrik filename pattern."
    )
    args = parser.parse_args()
    extract_geofabrik(
        country=args.country
    )


if __name__ == "__main__":
    main()




