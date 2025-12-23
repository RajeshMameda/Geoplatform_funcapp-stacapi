import azure.functions as func
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from ingest.db import make_engine
from sqlalchemy import text
from typing import Optional, Dict, Any, List
import os
import uvicorn
import logging

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# This is needed for Azure Functions to discover the app
app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

# Import STAC FastAPI components
from stac_fastapi.api.app import StacApi
from stac_fastapi.api.models import create_get_request_model, create_post_request_model
from stac_fastapi.pgstac.config import Settings
from stac_fastapi.extensions.core import (
    FieldsExtension,
    FilterExtension,
    # ContextExtension is not available in stac-fastapi-core 6.8.1
)
# Bulk transactions are not available in stac-fastapi-core 6.8.1
# from stac_fastapi.extensions.third_party.bulk_transactions import BulkTransactionsExtension
from stac_fastapi.pgstac.core import CoreCrudClient
from stac_fastapi.pgstac.db import close_db_connection, connect_to_db
from stac_fastapi.pgstac.types.search import PgstacSearch

# Database connection
engine = make_engine()

# STAC API Configuration
extensions = [
    FieldsExtension(),
    FilterExtension(),
    # ContextExtension is not available in stac-fastapi-core 6.8.1
    # ContextExtension(),
]

# Azure Function HTTP Trigger
@app.function_name(name="HttpTrigger")
@app.route(route="{*route}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def main(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    # Initialize FastAPI app
    fast_app = FastAPI(title="OGC ETL API", version="1.0.0")
    
    # Enable CORS
    fast_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    
    # Initialize STAC API
    api = StacApi(
        settings=Settings(),
        app=fast_app,
        title="OGC ETL STAC API",
        description="SpatioTemporal Asset Catalog API for OGC ETL",
        api_version="1.0.0",
        extensions=extensions,
        client=CoreCrudClient(),
    )
    
    # Connect to the database when the app starts
    @fast_app.on_event("startup")
    async def startup_event():
        await connect_to_db(fast_app)

    # Close database connection when the app shuts down
    @fast_app.on_event("shutdown")
    async def shutdown_event():
        await close_db_connection(fast_app)

    # Health check endpoint
    @fast_app.get("/health")
    async def health_check():
        try:
            # Test database connection
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return {"status": "healthy", "database": "connected"}
        except Exception as e:
            logger.exception("Health check failed")
            raise HTTPException(
                status_code=500,
                detail={
                    "status": "unhealthy",
                    "error": str(e),
                    "type": type(e).__name__
                }
            )

    # Original features endpoint for backward compatibility
    @fast_app.get("/api/features")
    async def get_features(feature_type: Optional[str] = None):
        """Get all features with optional filtering by type"""
        query = """
            SELECT
                name,
                type,
                area_km2,
                length_km,
                year_built,
                ST_AsGeoJSON(geometry)::json as geometry
            FROM public.geo_features
            WHERE 1=1
        """

        params = {}

        if feature_type:
            query += " AND type = :feature_type"
            params["feature_type"] = feature_type

        with engine.connect() as conn:
            result = conn.execute(text(query), params)
            features = [
                {
                    "type": "Feature",
                    "properties": {
                        "name": row[0],
                        "type": row[1],
                        "area_km2": float(row[2]) if row[2] else None,
                        "length_km": float(row[3]) if row[3] else None,
                        "year_built": int(row[4]) if row[4] else None
                    },
                    "geometry": row[5]
                }
                for row in result
            ]

        return {"type": "FeatureCollection", "features": features}
    
    # Handle the request asynchronously with the correct app instance
    return await func.AsgiMiddleware(fast_app).handle_async(req)

# For local development
if __name__ == "__main__":
    uvicorn.run("function_app:fast_app", host="0.0.0.0", port=8000, reload=True)