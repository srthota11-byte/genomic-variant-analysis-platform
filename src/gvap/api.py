"""Versioned catalog and opt-in local annotation HTTP service."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from gvap import catalog, database, matching, upload
from gvap.cli import db_cursor, manifest_from


def create_app(db=None, *, upload_config=None, reference=None):
    config = upload_config or upload.UploadConfig.from_env()

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = database.engine() if db is None else db
        app.state.upload_db = app.state.db
        try:
            if config.enabled:
                if db is None:
                    # Keep slow catalog traffic from holding the upload's connection slot.
                    app.state.upload_db = database.engine(
                        pool_size=1, max_overflow=0,
                        pool_timeout=upload.PROCESSING_TIMEOUT_SECONDS,
                        connect_args={"connect_timeout": 5},
                    )
                app.state.reference = reference or matching.verified(
                    Path(".cache/inputs"), manifest_from(Path("inputs.json"))
                )
            yield
        finally:
            if app.state.upload_db is not app.state.db:
                app.state.upload_db.dispose()
            if db is None:
                app.state.db.dispose()

    app = FastAPI(title="Genomic Variant Analysis Platform", version="3", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[config.origin], allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type", "X-GVAP-Assembly", "X-GVAP-Release"])
    upload.add_route(app, config)

    def read(operation, *args):
        try:
            with db_cursor(app.state.db) as (cursor, _):
                return operation(cursor, *args)
        except catalog.Missing as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/v1/dataset")
    def dataset():
        return read(lambda cursor: catalog.metadata(catalog.resolve(cursor)) | {"annotation_enabled": config.enabled})

    @app.get("/v1/contigs")
    def contigs(release_id: Annotated[str | None, Query(max_length=64)] = None):
        def list_contigs(cursor):
            release = catalog.resolve(cursor, release_id)
            return {"release_id": release["id"], "contigs": list(catalog.contigs_for(cursor, release).values())}

        return read(list_contigs)

    @app.get("/v1/search")
    def search(
        kind: Literal["gene", "variation_id", "allele_id", "rs", "coordinate"],
        value: Annotated[str, Query(min_length=1, max_length=128)],
        start: int | None = None, end: int | None = None,
        classification: Annotated[str | None, Query(max_length=512)] = None,
        review_status: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        release_id: Annotated[str | None, Query(max_length=64)] = None,
        cursor: Annotated[str | None, Query(max_length=384)] = None,
    ):
        try:
            query = catalog.Search(kind, value, start, end, classification, review_status, limit)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return read(catalog.search, query, release_id, cursor)

    @app.get("/v1/records/{record_id}")
    def record(record_id: str):
        return read(catalog.detail, record_id)

    return app
