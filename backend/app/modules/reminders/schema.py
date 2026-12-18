from app.infrastructure.schema import C, ID, JSON, String, TIME, Index, UniqueConstraint, table

# 同一对象、同一时刻只生成一个站内实例，保留全部触发依据。
reminders = table(
    "reminders",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
    C("entity_type", String(16), nullable=False),
    C("entity_id", ID, nullable=False),
    C("due_at", TIME, nullable=False),
    C("rules", JSON, nullable=False),
    C("devices", JSON, nullable=False),
    UniqueConstraint("library_id", "epoch", "entity_type", "entity_id", "due_at"),
    Index("ix_reminders_due", "library_id", "epoch", "due_at"),
)
