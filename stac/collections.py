from fastapi import APIRouter, HTTPException
from sqlalchemy import text, inspect
from ingest.db import make_engine
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field
from datetime import datetime

router = APIRouter()

# Pydantic Models
class SpatialExtent(BaseModel):
    bbox: List[List[float]] = Field(..., example=[[-180, -90, 180, 90]])

class TemporalExtent(BaseModel):
    interval: List[List[Optional[str]]] = Field(
        ...,
        example=[["2015-06-23T00:00:00Z", None]]
    )

class Extent(BaseModel):
    spatial: SpatialExtent
    temporal: TemporalExtent

class CollectionBase(BaseModel):
    id: str
    title: str
    description: str
    license: str
    extent: Extent

class CollectionCreate(CollectionBase):
    pass

class CollectionResponse(CollectionBase):
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

def ensure_collections_table_exists():
    """Ensure the collections table exists with the correct schema"""
    with make_engine().connect() as conn:
        # Check if we need to add the license column
        inspector = inspect(conn)
        columns = [col['name'] for col in inspector.get_columns('collections')]
        
        if 'license' not in columns:
            # Add the license column if it doesn't exist
            conn.execute(text("""
                ALTER TABLE collections 
                ADD COLUMN IF NOT EXISTS license TEXT;
            """))
        
        # Check if we need to add the timestamps
        if 'created_at' not in columns:
            conn.execute(text("""
                ALTER TABLE collections 
                ADD COLUMN IF NOT EXISTS created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
            """))
            
        if 'updated_at' not in columns:
            conn.execute(text("""
                ALTER TABLE collections 
                ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
            """))
            
        conn.commit()

@router.get("", response_model=List[Dict[str, Any]])
async def list_collections():
    """List all STAC collections"""
    ensure_collections_table_exists()
    with make_engine().connect() as conn:
        result = conn.execute(text("""
            SELECT 
                id, 
                title, 
                description,
                license,
                created_at,
                updated_at,
                ST_AsGeoJSON(extent)::json as extent
            FROM collections
            ORDER BY created_at DESC
        """))
        
        collections = []
        for row in result.mappings():
            col = dict(row)
            if col.get('extent') and 'coordinates' in col['extent']:
                coords = col['extent']['coordinates'][0]
                bbox = [coords[0][0], coords[0][1], coords[2][0], coords[2][1]]
                col['extent'] = {
                    'spatial': {'bbox': [bbox]},
                    'temporal': {'interval': [["2015-06-23T00:00:00Z", None]]}
                }
            collections.append(col)
            
        return collections

@router.post("", status_code=201, response_model=Dict[str, Any])
async def create_collection(collection: CollectionCreate):
    """Create a new STAC collection"""
    try:
        ensure_collections_table_exists()
        collection_dict = collection.dict()
        bbox = collection_dict["extent"]["spatial"]["bbox"][0]
        bbox_polygon = f"POLYGON(({bbox[0]} {bbox[1]}, {bbox[2]} {bbox[1]}, {bbox[2]} {bbox[3]}, {bbox[0]} {bbox[3]}, {bbox[0]} {bbox[1]}))"
        
        with make_engine().begin() as conn:
            # First, check if the collections table exists, if not create it
            inspector = inspect(conn)
            if 'collections' not in inspector.get_table_names():
                conn.execute(text("""
                    CREATE TABLE collections (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        description TEXT,
                        license TEXT,
                        extent GEOMETRY(POLYGON, 4326),
                        created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    )
                """))
            
            # Insert the new collection
            result = conn.execute(
                text("""
                    INSERT INTO collections (id, title, description, license, extent)
                    VALUES (:id, :title, :description, :license, ST_GeomFromText(:extent_wkt, 4326))
                    ON CONFLICT (id) DO UPDATE 
                    SET 
                        title = EXCLUDED.title,
                        description = EXCLUDED.description,
                        license = EXCLUDED.license,
                        extent = EXCLUDED.extent,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id, created_at, updated_at
                """),
                {
                    "id": collection_dict["id"],
                    "title": collection_dict["title"],
                    "description": collection_dict["description"],
                    "license": collection_dict["license"],
                    "extent_wkt": bbox_polygon
                }
            )
            
            created = result.mappings().first()
            if not created:
                raise HTTPException(
                    status_code=500,
                    detail="Failed to create collection"
                )
            
            response = collection_dict.copy()
            response.update({
                "created_at": created["created_at"].isoformat(),
                "updated_at": created["updated_at"].isoformat()
            })
            
            return response
    
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=f"Error creating collection: {str(e)}"
        )

@router.get("/{collection_id}", response_model=Dict[str, Any])
async def get_collection(collection_id: str):
    """Get a specific collection by ID"""
    ensure_collections_table_exists()
    with make_engine().connect() as conn:
        result = conn.execute(
            text("""
                SELECT 
                    id, 
                    title, 
                    description,
                    license,
                    created_at,
                    updated_at,
                    ST_AsGeoJSON(extent)::json as extent
                FROM collections
                WHERE id = :collection_id
            """),
            {"collection_id": collection_id}
        )
        collection = result.mappings().first()
        if not collection:
            raise HTTPException(status_code=404, detail="Collection not found")
            
        collection_dict = dict(collection)
        if collection_dict.get('extent') and 'coordinates' in collection_dict['extent']:
            coords = collection_dict['extent']['coordinates'][0]
            bbox = [coords[0][0], coords[0][1], coords[2][0], coords[2][1]]
            collection_dict['extent'] = {
                'spatial': {'bbox': [bbox]},
                'temporal': {'interval': [["2015-06-23T00:00:00Z", None]]}
            }
            
        if 'created_at' in collection_dict and collection_dict['created_at']:
            collection_dict['created_at'] = collection_dict['created_at'].isoformat()
        if 'updated_at' in collection_dict and collection_dict['updated_at']:
            collection_dict['updated_at'] = collection_dict['updated_at'].isoformat()
            
        return collection_dict