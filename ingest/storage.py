import os
from azure.storage.blob import BlobServiceClient


def download_blob_to_bytes(blob_path: str) -> bytes:
    """
    Download a blob from Azure Blob Storage and return raw bytes.
    blob_path format: <container>/<path/to/blob>
    """

    conn_str = os.environ["BLOB_CONN_STR"]

    # Split container and blob name from blob_path
    container_name, blob_name = blob_path.split("/", 1)

    blob_service_client = BlobServiceClient.from_connection_string(conn_str)

    blob_client = blob_service_client.get_blob_client(
        container=container_name,
        blob=blob_name,
    )

    return blob_client.download_blob().readall()
