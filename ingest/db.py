import os
from sqlalchemy import create_engine
from urllib.parse import quote_plus

def make_engine():
    host = "geodata-postgres.postgres.database.azure.com"
    port = "5432"
    db = "postgres"
    user = "geoadmin"  # Removed @server-name since it's not needed in the connection string
    pwd = "Mameda@1010"
    sslmode = "require"

    # Format: postgresql+psycopg2://username:password@host:port/database?sslmode=require
    url = f"postgresql+psycopg2://{user}:{quote_plus(pwd)}@{host}:{port}/{db}?sslmode={sslmode}"
    return create_engine(url, pool_pre_ping=True)