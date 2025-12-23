import os
import zipfile
import tempfile

import geopandas as gpd

from .storage import download_blob_to_bytes
from .db import make_engine


def _read_geojson_from_bytes(data: bytes) -> gpd.GeoDataFrame:
    """
    Read a GeoJSON file from raw bytes into a GeoDataFrame.
    """
    with tempfile.NamedTemporaryFile(
        suffix=".geojson", delete=False
    ) as tmp_file:
        tmp_file.write(data)
        tmp_path = tmp_file.name

    try:
        return gpd.read_file(tmp_path)
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _read_zipped_shapefile_from_bytes(data: bytes) -> gpd.GeoDataFrame:
    """
    Read a zipped Shapefile from raw bytes into a GeoDataFrame.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        zip_path = os.path.join(tmp_dir, "shapefile.zip")

        with open(zip_path, "wb") as f:
            f.write(data)

        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(tmp_dir)

        shp_path = None
        for root, _, files in os.walk(tmp_dir):
            for file in files:
                if file.lower().endswith(".shp"):
                    shp_path = os.path.join(root, file)
                    break

        if not shp_path:
            raise ValueError("No .shp file found inside the zip archive")

        return gpd.read_file(shp_path)


def _clean(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """
    Clean and normalize a GeoDataFrame:
    - Remove null geometries
    - Fix invalid geometries
    - Normalize CRS to EPSG:4326
    - Standardize column names
    """
    gdf = gdf[gdf.geometry.notnull()].copy()

    # Fix invalid geometries
    gdf["geometry"] = gdf["geometry"].buffer(0)

    # Normalize CRS
    if gdf.crs is None:
        gdf = gdf.set_crs(epsg=4326)
    else:
        gdf = gdf.to_crs(epsg=4326)

    # Normalize column names
    gdf.columns = [col.lower().replace(" ", "_") for col in gdf.columns]

    return gdf


def _write_to_postgis(gdf: gpd.GeoDataFrame, table: str) -> None:
    """
    Write a GeoDataFrame to a PostGIS table.
    Supports schema-qualified table names.
    """
    engine = make_engine()

    if "." in table:
        schema, table_name = table.split(".", 1)
    else:
        schema, table_name = "public", table

    gdf.to_postgis(
        name=table_name,
        con=engine,
        schema=schema,
        if_exists="replace",
        index=False,
    )


def run_ingestion(blob_path: str, table: str) -> dict:
    """
    End-to-end ingestion pipeline:
    - Download geospatial file from Azure Blob Storage
    - Read GeoJSON or zipped Shapefile
    - Clean and normalize geometries
    - Load into PostGIS
    """
    raw_bytes = download_blob_to_bytes(blob_path)

    if blob_path.lower().endswith((".geojson", ".json")):
        gdf = _read_geojson_from_bytes(raw_bytes)
        source_type = "geojson"

    elif blob_path.lower().endswith(".zip"):
        gdf = _read_zipped_shapefile_from_bytes(raw_bytes)
        source_type = "zipped_shapefile"

    else:
        raise ValueError(
            "Unsupported format. Use .geojson/.json or zipped shapefile (.zip)"
        )

    rows_before = len(gdf)
    gdf = _clean(gdf)
    rows_loaded = len(gdf)

    _write_to_postgis(gdf, table)

    return {
        "status": "ok",
        "blob": blob_path,
        "source_type": source_type,
        "table": table,
        "rows_before": rows_before,
        "rows_loaded": rows_loaded,
        "crs": str(gdf.crs),
    }
