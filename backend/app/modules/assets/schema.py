from app.infrastructure.schema import C, CHAR, COUNT, ID, String, TIME, table

uploads = table(
    "uploads",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
    C("note_id", ID),
    C("capture_id", ID),
    C("capture_authorization", COUNT),
    C("category", String(16), nullable=False),
    C("original_name", String(255), nullable=False),
    C("declared_mime", String(255), nullable=False),
    C("expected_bytes", COUNT, nullable=False),
    C("received_bytes", COUNT),
    C("sha256", CHAR(64)),
    C("state", String(24), nullable=False),
    C("receive_token", ID),
    C("temp_key", String(255)),
    C("reserved_asset_id", ID, nullable=False),
    C("final_key", String(255), nullable=False),
)
assets = table(
    "assets",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("owner_note_id", ID),
    C("capture_id", ID),
    C("upload_id", ID, unique=True),
    C("storage_key", String(255), nullable=False),
    C("original_name", String(255), nullable=False),
    C("mime", String(255), nullable=False),
    C("bytes", COUNT, nullable=False),
    C("sha256", CHAR(64), nullable=False),
    C("state", String(24), nullable=False),
    C("thumbnail_status", String(24), nullable=False),
    C("created_at", TIME, nullable=False),
)
refs = table(
    "asset_refs",
    C("asset_id", ID, primary_key=True),
    C("ref_kind", String(24), primary_key=True),
    C("ref_owner_id", ID, primary_key=True),
)
links = table(
    "note_links",
    C("source_id", ID, primary_key=True),
    C("target_id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
)
