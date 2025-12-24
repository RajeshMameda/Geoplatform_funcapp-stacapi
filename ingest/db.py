import os
import logging
from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient
from sqlalchemy import create_engine, text  # Added text import here
from urllib.parse import quote_plus

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def get_secret(secret_name: str) -> str:
    """Retrieve a secret from Azure Key Vault"""
    try:
        key_vault_url = "https://geolab.vault.azure.net"
        credential = DefaultAzureCredential()
        client = SecretClient(vault_url=key_vault_url, credential=credential)
        return client.get_secret(secret_name).value
    except Exception as e:
        logger.error(f"Failed to retrieve secret {secret_name}: {str(e)}")
        raise

def make_engine():
    """Create a SQLAlchemy engine for PostgreSQL with connection pooling"""
    try:
        logger.info("Attempting to create database engine...")
        # Get all required secrets
        host = get_secret("db-host")
        user = get_secret("db-user")
        pwd = get_secret("db-password")
        db = get_secret("db-name")
        sslmode = "require"

        # Format the connection string
        url = f"postgresql+psycopg2://{user}:{quote_plus(pwd)}@{host}:5432/{db}?sslmode={sslmode}"
        
        logger.info("Creating database engine...")
        # Create engine with connection pooling
        engine = create_engine(
            url,
            pool_size=5,
            max_overflow=10,
            pool_timeout=30,
            pool_recycle=1800,
            pool_pre_ping=True,
            echo=True  # Enable SQL query logging for debugging
        )
        
        # Test the connection
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            logger.info("Successfully connected to the database")
            
        return engine
        
    except Exception as e:
        logger.error(f"Error creating database engine: {str(e)}", exc_info=True)
        raise