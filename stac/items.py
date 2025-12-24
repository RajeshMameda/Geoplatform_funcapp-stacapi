from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import text, exc
from typing import Dict, Any, List, Optional
import json
import logging
from datetime import datetime
from pydantic import BaseModel, ValidationError
from geoalchemy2.shape import from_shape
from shapely.geometry import shape as shapely_shape
import geoalchemy2.functions as gfunc
from ingest.db import make_engine

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()

# Pydantic models for request/response validation
class Geometry(BaseModel):
    type: str
    coordinates: list

class Properties(BaseModel):
    datetime: Optional[datetime] = None
    
    class Config:
        extra = "allow"  # This allows additional fields in the model

class STACItemCreate(BaseModel):
    id: str
    type: str = "Feature"
    geometry: Geometry
    properties: Dict[str, Any]
    collection: Optional[str] = None

class STACItemResponse(STACItemCreate):
    links: List[Dict[str, str]] = []

@router.get("", response_model=Dict[str, Any])
async def search_items(
    collection_id: str,
    bbox: Optional[str] = Query(
        None, 
        description="Bounding box in 'minx,miny,maxx,maxy' format in WGS84"
    ),
    datetime: Optional[str] = Query(
        None,
        description="Temporal filter in ISO 8601 format"
    ),
    limit: int = Query(
        10, 
        ge=1, 
        le=1000,
        description="Maximum number of items to return"
    )
):
    """
    Search for STAC items within a collection.
    Supports spatial (bbox) and temporal (datetime) filtering.
    """
    try:
        with make_engine().connect() as conn:
            # Check if collection exists
            collection_exists = conn.execute(
                text("SELECT EXISTS(SELECT 1 FROM collections WHERE id = :collection_id)"),
                {"collection_id": collection_id}
            ).scalar()
            
            if not collection_exists:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Collection '{collection_id}' not found"
                )

            # Base query
            query = """
                SELECT 
                    id, 
                    collection,
                    properties::jsonb as properties,
                    ST_AsGeoJSON(geometry)::json as geometry
                FROM items
                WHERE collection = :collection_id
            """
            
            params = {
                "collection_id": collection_id,
                "limit": limit
            }
            
            # Add bbox filter if provided
            if bbox:
                try:
                    bbox_coords = [float(coord) for coord in bbox.split(',')]
                    if len(bbox_coords) != 4:
                        raise ValueError("Bounding box must have 4 coordinates")
                    
                    query += " AND ST_Intersects(geometry, ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326))"
                    params.update({
                        "minx": bbox_coords[0],
                        "miny": bbox_coords[1],
                        "maxx": bbox_coords[2],
                        "maxy": bbox_coords[3]
                    })
                except ValueError as e:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid bbox parameter: {str(e)}. Expected format: 'minx,miny,maxx,maxy'"
                    )
            
            # Add datetime filter if provided
            if datetime:
                try:
                    # Simple datetime filter - can be enhanced for ranges
                    query += " AND (properties->>'datetime')::timestamp >= :datetime"
                    params["datetime"] = datetime
                except Exception as e:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid datetime format: {str(e)}. Use ISO 8601 format."
                    )
            
            # Add limit
            query += " ORDER BY (properties->>'datetime') DESC NULLS LAST LIMIT :limit"
            
            # Execute the query
            result = conn.execute(text(query), params)
            
            # Process results
            features = []
            for row in result.mappings():
                try:
                    properties = row.get('properties', {})
                    if isinstance(properties, str):
                        properties = json.loads(properties)
                    
                    feature = {
                        "type": "Feature",
                        "id": row['id'],
                        "collection": row['collection'],
                        "properties": properties,
                        "geometry": row['geometry'],
                        "links": [
                            {
                                "rel": "self",
                                "href": f"/collections/{row['collection']}/items/{row['id']}",
                                "type": "application/geo+json"
                            },
                            {
                                "rel": "collection",
                                "href": f"/collections/{row['collection']}",
                                "type": "application/json"
                            }
                        ]
                    }
                    features.append(feature)
                except Exception as e:
                    logger.warning(f"Error processing item {row.get('id')}: {str(e)}")
                    continue
            
            # Prepare response
            response = {
                "type": "FeatureCollection",
                "features": features,
                "links": [
                    {
                        "rel": "self",
                        "href": f"/collections/{collection_id}/items",
                        "type": "application/geo+json"
                    },
                    {
                        "rel": "collection",
                        "href": f"/collections/{collection_id}",
                        "type": "application/json"
                    }
                ],
                "timeStamp": datetime.utcnow().isoformat() + "Z",
                "numberMatched": len(features),
                "numberReturned": len(features)
            }
            
            return response

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error searching items")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to search items: {str(e)}"
        )

@router.post("", status_code=status.HTTP_201_CREATED, response_model=Dict[str, Any])
async def create_item(collection_id: str, request: Request):
    """
    Create a new STAC item in the specified collection.
    The item must be a valid GeoJSON Feature.
    """
    try:
        # Get and parse request body
        try:
            body_bytes = await request.body()
            body_text = body_bytes.decode('utf-8') if isinstance(body_bytes, bytes) else str(body_bytes)
            item_data = json.loads(body_text)
        except json.JSONDecodeError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid JSON: {str(e)}"
            )
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Error reading request body: {str(e)}"
            )
        
        # Validate item structure
        try:
            item = STACItemCreate(**item_data)
            item_dict = item.dict(exclude_unset=True)
            
            # Ensure collection ID in URL matches item's collection if provided
            if item.collection and item.collection != collection_id:
                raise ValueError("Collection ID in URL does not match item collection")
            
            # Set collection from URL if not provided in item
            item_dict['collection'] = collection_id
            
            # Validate geometry
            try:
                shapely_geom = shapely_shape(item.geometry.dict())
                if not shapely_geom.is_valid:
                    raise ValueError("Invalid geometry")
            except Exception as e:
                raise ValueError(f"Invalid geometry: {str(e)}")
                
        except ValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=json.loads(e.json())
            )
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e)
            )
        
        # Process the item in a transaction
        with make_engine().begin() as conn:
            # Check if collection exists
            collection_exists = conn.execute(
                text("SELECT EXISTS(SELECT 1 FROM collections WHERE id = :collection_id)"),
                {"collection_id": collection_id}
            ).scalar()
            
            if not collection_exists:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Collection '{collection_id}' not found"
                )
            
            # Create items table if it doesn't exist
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT NOT NULL,
                    collection TEXT NOT NULL,
                    properties JSONB,
                    geometry GEOMETRY(GEOMETRY, 4326),
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (id, collection),
                    CONSTRAINT fk_collection
                        FOREIGN KEY(collection) 
                        REFERENCES collections(id)
                        ON DELETE CASCADE
                )
            """))
            
            # Create index on collection if it doesn't exist
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_items_collection ON items(collection)
            """))
            
            # Create GIST index on geometry if it doesn't exist
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_items_geometry ON items USING GIST (geometry)
            """))
            
            # Convert geometry to WKB
            geom_wkb = from_shape(shapely_shape(item.geometry.dict()), srid=4326)
            
            # Insert or update the item
            conn.execute(
                text("""
                    INSERT INTO items (id, collection, properties, geometry)
                    VALUES (:id, :collection, :properties, ST_GeomFromWKB(ST_AsEWKB(:geometry), 4326))
                    ON CONFLICT (id, collection) DO UPDATE 
                    SET 
                        properties = EXCLUDED.properties,
                        geometry = EXCLUDED.geometry,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id, collection, 
                             ST_AsGeoJSON(geometry)::json as geometry,
                             properties,
                             created_at,
                             updated_at
                """),
                {
                    "id": item.id,
                    "collection": collection_id,
                    "properties": json.dumps(item.properties),
                    "geometry": geom_wkb
                }
            )
            
            # Get the created/updated item
            result = conn.execute(
                text("""
                    SELECT 
                        id, 
                        collection,
                        properties::jsonb as properties,
                        ST_AsGeoJSON(geometry)::json as geometry,
                        created_at,
                        updated_at
                    FROM items
                    WHERE id = :id AND collection = :collection
                """),
                {"id": item.id, "collection": collection_id}
            ).fetchone()
            
            if not result:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to retrieve created item"
                )
            
            # Prepare response
            response = {
                "id": result['id'],
                "type": "Feature",
                "collection": result['collection'],
                "geometry": result['geometry'],
                "properties": dict(result['properties']) if result['properties'] else {},
                "links": [
                    {
                        "rel": "self",
                        "href": f"/collections/{collection_id}/items/{item.id}",
                        "type": "application/geo+json"
                    },
                    {
                        "rel": "collection",
                        "href": f"/collections/{collection_id}",
                        "type": "application/json"
                    },
                    {
                        "rel": "parent",
                        "href": f"/collections/{collection_id}",
                        "type": "application/json"
                    }
                ]
            }
            
            return response

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error creating item")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create item: {str(e)}"
        )

@router.get("/{item_id}", response_model=Dict[str, Any])
async def get_item(collection_id: str, item_id: str):
    """Get a specific STAC item by ID"""
    try:
        with make_engine().connect() as conn:
            # Check if collection exists
            collection_exists = conn.execute(
                text("SELECT EXISTS(SELECT 1 FROM collections WHERE id = :collection_id)"),
                {"collection_id": collection_id}
            ).scalar()
            
            if not collection_exists:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Collection '{collection_id}' not found"
                )
            
            # Get the item
            result = conn.execute(
                text("""
                    SELECT 
                        id, 
                        collection,
                        properties::jsonb as properties,
                        ST_AsGeoJSON(geometry)::json as geometry,
                        created_at,
                        updated_at
                    FROM items
                    WHERE id = :item_id AND collection = :collection_id
                """),
                {"item_id": item_id, "collection_id": collection_id}
            ).fetchone()
            
            if not result:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Item '{item_id}' not found in collection '{collection_id}'"
                )
            
            # Prepare response
            response = {
                "id": result['id'],
                "type": "Feature",
                "collection": result['collection'],
                "geometry": result['geometry'],
                "properties": dict(result['properties']) if result['properties'] else {},
                "links": [
                    {
                        "rel": "self",
                        "href": f"/collections/{collection_id}/items/{item_id}",
                        "type": "application/geo+json"
                    },
                    {
                        "rel": "collection",
                        "href": f"/collections/{collection_id}",
                        "type": "application/json"
                    },
                    {
                        "rel": "parent",
                        "href": f"/collections/{collection_id}",
                        "type": "application/json"
                    }
                ]
            }
            
            return response

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error retrieving item {item_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve item: {str(e)}"
        )