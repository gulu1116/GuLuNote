from app.infrastructure.schema import C, ID, JSON, String, TIME, table

transfers = table(
    "transfer_requests",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
    C("kind", String(32), nullable=False),
    C("state", String(32), nullable=False),
    C("payload_json", JSON, nullable=False),
    C("result_key", String(255)),
    C("job_id", ID),
    C("created_at", TIME, nullable=False),
)
