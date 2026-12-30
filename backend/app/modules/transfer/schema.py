from app.infrastructure.schema import C, ID, JSON, String, TIME, epoch_entity

transfers = epoch_entity(
    "transfer_requests",
    C("kind", String(32), nullable=False),
    C("state", String(32), nullable=False),
    C("payload_json", JSON, nullable=False),
    C("result_key", String(255)),
    C("job_id", ID),
    C("created_at", TIME, nullable=False),
)
