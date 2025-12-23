import json
import azure.functions as func

from .etl import run_ingestion


def main(req: func.HttpRequest) -> func.HttpResponse:
    try:
        blob = req.params.get("blob")
        table = req.params.get("table", "public.geo_features")

        if not blob:
            return func.HttpResponse(
                json.dumps({"error": "Missing required query param: blob"}),
                status_code=400,
                mimetype="application/json",
            )

        result = run_ingestion(blob_path=blob, table=table)

        return func.HttpResponse(
            json.dumps(result),
            status_code=200,
            mimetype="application/json",
        )

    except Exception as e:
        return func.HttpResponse(
            json.dumps({"error": str(e)}),
            status_code=500,
            mimetype="application/json",
        )
