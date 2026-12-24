from app.infrastructure.schema import (
    C,
    COUNT,
    ID,
    JSON,
    Date,
    Index,
    Integer,
    String,
    TIME,
    UniqueConstraint,
    table,
)

# 进行中和暂停中的行独占库的活动槽。其他行置 NULL，允许保留多轮历史。
focus_sessions = table(
    "focus_sessions",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("active_library", ID),
    C("status", String(16), nullable=False),
    C("minutes", Integer, nullable=False),
    C("started_at", TIME, nullable=False),
    C("running_since", TIME),
    C("ended_at", TIME),
    C("segments", JSON, nullable=False),
    C("target", JSON),
    C("remark", String(512), nullable=False),
    C("revision", COUNT, nullable=False),
    UniqueConstraint("active_library"),
    Index("ix_focus_library_end", "library_id", "ended_at"),
)

habits = table(
    "habits",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("title", String(128), nullable=False),
    C("icon", String(12), nullable=False),
    C("remark", String(512), nullable=False),
    C("area_id", ID),
    C("start_day", Date, nullable=False),
    C("end_day", Date),
    C("rules", JSON, nullable=False),
    C("breaks", JSON, nullable=False),
    C("status", String(16), nullable=False),
    C("position", Integer, nullable=False),
    C("revision", COUNT, nullable=False),
    Index("ix_habits_library_position", "library_id", "position"),
)

habit_checks = table(
    "habit_checks",
    C("library_id", ID, nullable=False),
    C("habit_id", ID, primary_key=True),
    C("day", Date, primary_key=True),
    C("remark", String(512), nullable=False),
    Index("ix_habit_checks_day", "library_id", "day"),
)

routine_preferences = table(
    "routine_preferences",
    C("library_id", ID, primary_key=True),
    C("kind", String(32), primary_key=True),
    C("data", JSON, nullable=False),
)
