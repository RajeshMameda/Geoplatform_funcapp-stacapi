import json
import os
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List
from urllib.parse import urlencode

import azure.functions as func
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from ingest.db import make_engine

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Import STAC routers
from stac.collections import router as collections_router
from stac.items import router as items_router

def create_fastapi_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    logger.info("Initializing FastAPI application")
    fast_app = FastAPI(
        title="OGC ETL API",
        version="1.0.0",
        description="OGC API with STAC support",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        root_path=os.environ.get("API_PREFIX", ""),
        default_response_class=JSONResponse
    )
    
    # Enable CORS
    fast_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"]
    )
    
    # Include STAC routers with updated prefix
    fast_app.include_router(
        collections_router,
        prefix="/stac/collections",
        tags=["collections"]
    )
    
    fast_app.include_router(
        items_router,
        prefix="/stac/collections/{collection_id}/items",
        tags=["items"]
    )
    
    # STAC API root endpoints
    @fast_app.get("/", response_class=JSONResponse, include_in_schema=False)
    async def root(request: Request):
        base_url = str(request.base_url).rstrip("/")
        return {
            "stac_version": "1.0.0",
            "id": "stac-api",
            "title": "OGC ETL STAC API",
            "description": "SpatioTemporal Asset Catalog API",
            "type": "Catalog",
            "conformsTo": [
                "https://api.stacspec.org/v1.0.0/core",
                "https://api.stacspec.org/v1.0.0/collections"
            ],
            "links": [
                {
                    "rel": "self",
                    "href": f"{base_url}/",
                    "type": "application/json"
                },
                {
                    "rel": "root",
                    "href": f"{base_url}/",
                    "type": "application/json"
                },
                {
                    "rel": "collections",
                    "href": f"{base_url}/stac/collections",
                    "type": "application/json"
                },
                {
                    "rel": "conformance",
                    "href": f"{base_url}/conformance",
                    "type": "application/json"
                },
                {
                    "rel": "service-desc",
                    "href": f"{base_url}/openapi.json",
                    "type": "application/vnd.oai.openapi+json;version=3.0"
                },
                {
                    "rel": "service-doc",
                    "href": f"{base_url}/docs",
                    "type": "text/html"
                }
            ]
        }

    @fast_app.get("/conformance")
    async def conformance():
        return {
            "conformsTo": [
                "https://api.stacspec.org/v1.0.0/core",
                "https://api.stacspec.org/v1.0.0/collections",
                "https://api.stacspec.org/v1.0.0/ogcapi-features"
            ]
        }

    # Health check endpoint
    @fast_app.get("/health")
    async def health_check():
        logger.info("Health check endpoint called")
        try:
            logger.info("Attempting to connect to database...")
            engine = make_engine()
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                conn.close()
            logger.info("Database connection successful")
            
            response = {
                "status": "healthy",
                "database": "connected",
                "timestamp": datetime.utcnow().isoformat()
            }
            logger.info(f"Health check response: {response}")
            return response
            
        except Exception as e:
            error_msg = f"Health check failed: {str(e)}"
            logger.exception(error_msg)
            raise HTTPException(
                status_code=500,
                detail={
                    "status": "unhealthy",
                    "error": str(e),
                    "timestamp": datetime.utcnow().isoformat()
                }
            )

    return fast_app

# Create the FastAPI app
fast_app = create_fastapi_app()

# Azure Function HTTP Trigger
app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

def normalize_path(path: str) -> str:
    """Normalize the path by removing the /api prefix if present."""
    path = path.lstrip('/')
    if path.startswith('api/'):
        path = path[4:]
    return path

# Main function for Azure Functions
@app.function_name(name="HttpTrigger")
@app.route(route="api/{*route}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
async def main(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    logger.info(f"Received {req.method} request for {req.url}")
    
    # Handle CORS preflight requests
    if req.method == "OPTIONS":
        logger.info("Handling OPTIONS preflight request")
        return func.HttpResponse(
            status_code=200,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, PATCH, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization"
            }
        )
    
    try:
        # Get the path from route parameters
        path = req.route_params.get("route", "")
        path = normalize_path(path)
        
        # Get query parameters
        query_string = urlencode(req.params, doseq=True).encode('utf-8')
        
        # Get request body and content type
        content_type = req.headers.get('content-type', '')
        body = req.get_body()  # Synchronous call, no await needed
        
        # Create headers, ensuring content-type is properly set
        headers = [(k.lower().encode(), v.encode()) for k, v in req.headers.items()]
        if content_type and 'content-type' not in {h[0].decode() for h in headers}:
            headers.append((b'content-type', content_type.encode()))
        
        # Create ASGI scope
        scope = {
            "type": "http",
            "method": req.method,
            "path": f"/{path}",
            "headers": headers,
            "query_string": query_string,
            "http_version": "1.1",
            "scheme": "http",
            "client": None,
            "server": None,
            "asgi": {"version": "3.0"}
        }
        
        # Create a simple ASGI receive function
        async def receive():
            return {
                "type": "http.request",
                "body": body,
                "more_body": False
            }
        
        # Create a simple ASGI send function
        response_headers = []
        response_status = 200
        response_body = b""
        
        async def send(message):
            nonlocal response_status, response_body
            if message["type"] == "http.response.start":
                response_status = message["status"]
                response_headers.extend((k.decode(), v.decode()) for k, v in message.get("headers", []))
            elif message["type"] == "http.response.body":
                response_body += message.get("body", b"")
        
        # Call the FastAPI app
        await fast_app(scope, receive, send)
        
        # Build response headers, ensuring Content-Length is set correctly
        headers = dict(response_headers)
        if "content-length" not in (k.lower() for k in headers.keys()):
            headers["Content-Length"] = str(len(response_body))
        
        # Ensure CORS headers are set
        headers.setdefault("Access-Control-Allow-Origin", "*")
        
        # Return the response
        return func.HttpResponse(
            body=response_body,
            status_code=response_status,
            headers=headers
        )
        
    except Exception as e:
        logger.exception("Error processing request")
        error_response = {
            "status": "error",
            "error": str(e),
            "timestamp": datetime.utcnow().isoformat()
        }
        error_body = json.dumps(error_response).encode("utf-8")
        return func.HttpResponse(
            body=error_body,
            status_code=500,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(error_body)),
                "Access-Control-Allow-Origin": "*"
            }
        )