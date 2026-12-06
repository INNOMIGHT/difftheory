
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    MetaData,
    Table,
    func,
    inspect,
    select,
)

from app.database.database import SessionLocal


OUTPUT = Path("research/reports/dataset_audit.json")

OBSERVATION_WINDOW = 30
PREDICTION_HORIZON = 30
MINIMUM_MATCHES = OBSERVATION_WINDOW + PREDICTION_HORIZON

# Riot ranked solo/duo queue.
RANKED_QUEUE_ID = 420


def describe_schema(db):
    engine = db.get_bind()
    inspector = inspect(engine)
    tables = inspector.get_table_names()

    schema = {}

    for table_name in tables:
        columns = inspector.get_columns(table_name)

        schema[table_name] = [
            column["name"]
            for column in columns
        ]

    return schema


def find_rank_tables(schema):
    candidates = []

    for name, columns in schema.items():
        lower_name = name.lower()
        lower_columns = {
            col.lower()
            for col in columns
        }

        if (
            "rank" in lower_name
            or "league" in lower_name
            or "snapshot" in lower_name
        ):
            candidates.append({
                "table": name,
                "columns": columns,
                "has_tier": "tier" in lower_columns,
                "has_rank": "rank" in lower_columns,
                "has_division": (
                    "division" in lower_columns
                ),
                "has_timestamp": bool(
                    lower_columns.intersection({
                        "recorded_at",
                        "captured_at",
                        "snapshot_at",
                        "observed_at",
                        "created_at",
                        "updated_at",
                    })
                ),
            })

    return candidates


def find_match_table(schema):
    for name, columns in schema.items():
        colset = set(columns)

        if (
            "game_creation" in colset
            and "queue_id" in colset
            and "id" in colset
        ):
            return name

    return None


def find_participant_table(schema):
    for name, columns in schema.items():
        colset = set(columns)

        if (
            "puuid" in colset
            and "match_id" in colset
        ):
            return name

    return None


def audit_match_coverage(db, schema):
    match_table_name = find_match_table(schema)
    participant_table_name = find_participant_table(schema)

    if not match_table_name or not participant_table_name:
        return {
            "status": "TABLES_NOT_IDENTIFIED",
            "match_table": match_table_name,
            "participant_table": participant_table_name,
        }

    engine = db.get_bind()
    metadata = MetaData()

    matches = Table(
        match_table_name,
        metadata,
        autoload_with=engine,
    )

    participants = Table(
        participant_table_name,
        metadata,
        autoload_with=engine,
    )

    # Resolve the actual foreign-key relationship.
    # Do not assume match_id references matches.id.
    match_fk = None

    for fk in participants.c.match_id.foreign_keys:
        if fk.column.table.name == match_table_name:
            match_fk = fk.column
            break

    if match_fk is None:
        return {
            "status": "JOIN_NOT_IDENTIFIED",
            "match_table": match_table_name,
            "participant_table": participant_table_name,
            "reason": (
                "No declared FK from participant.match_id "
                "to the identified match table."
            ),
        }

    join_condition = (
        participants.c.match_id == match_fk
    )

    rows = db.execute(
        select(
            participants.c.puuid.label("puuid"),
            func.count(
                func.distinct(matches.c.id)
            ).label("match_count"),
        )
        .select_from(
            participants.join(
                matches,
                join_condition,
            )
        )
        .where(
            matches.c.queue_id == RANKED_QUEUE_ID,
            matches.c.game_creation.is_not(None),
            participants.c.puuid.is_not(None),
        )
        .group_by(
            participants.c.puuid
        )
    ).all()

    counts = [
        int(row.match_count)
        for row in rows
    ]

    distribution = {
        "0_to_9": 0,
        "10_to_29": 0,
        "30_to_59": 0,
        "60_to_99": 0,
        "100_plus": 0,
    }

    for n in counts:
        if n < 10:
            distribution["0_to_9"] += 1
        elif n < 30:
            distribution["10_to_29"] += 1
        elif n < 60:
            distribution["30_to_59"] += 1
        elif n < 100:
            distribution["60_to_99"] += 1
        else:
            distribution["100_plus"] += 1

    eligible = [
        n
        for n in counts
        if n >= MINIMUM_MATCHES
    ]

    return {
        "status": "OK",
        "ranked_queue_id": RANKED_QUEUE_ID,
        "players_with_ranked_matches": len(counts),
        "players_with_30_plus": sum(
            n >= 30 for n in counts
        ),
        "players_with_60_plus": len(eligible),
        "players_with_100_plus": sum(
            n >= 100 for n in counts
        ),
        "maximum_matches_per_player": max(
            counts,
            default=0,
        ),
        "total_unique_player_match_observations": sum(
            counts
        ),
        "distribution": distribution,
        "eligible_by_count_only": True,
        "note": (
            "60 stored matches is necessary but not "
            "sufficient. Continuity, chronology, "
            "rank snapshots, queue consistency, "
            "and complete labels must also be verified."
        ),
    }


def main():
    db = SessionLocal()

    try:
        schema = describe_schema(db)

        rank_tables = find_rank_tables(schema)

        coverage = audit_match_coverage(
            db,
            schema,
        )

        relevant_schema = {
            name: columns
            for name, columns in schema.items()
            if any(
                term in name.lower()
                for term in (
                    "match",
                    "participant",
                    "league",
                    "rank",
                    "snapshot",
                    "analysis",
                )
            )
        }

        report = {
            "generated_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "research": {
                "observation_window": OBSERVATION_WINDOW,
                "prediction_horizon": PREDICTION_HORIZON,
                "minimum_matches": MINIMUM_MATCHES,
                "primary_target": (
                    "net improvement of at least "
                    "one ranked division"
                ),
            },
            "relevant_database_schema": relevant_schema,
            "rank_table_candidates": rank_tables,
            "match_coverage": coverage,
            "historical_rank_labels_verified": False,
        }

        OUTPUT.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        OUTPUT.write_text(
            json.dumps(
                report,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )

        print("\nDIFFTHEORY RESEARCH DATASET AUDIT")
        print("=" * 52)

        print("\nMATCH COVERAGE")
        print(
            json.dumps(
                coverage,
                indent=2,
            )
        )

        print("\nPOTENTIAL RANK TABLES")

        for table in rank_tables:
            print(
                f"  {table['table']}: "
                f"{', '.join(table['columns'])}"
            )

        print("\nREPORT")
        print(OUTPUT.resolve())

        print(
            "\nHistorical rank labels still require "
            "manual verification."
        )

    finally:
        db.close()


if __name__ == "__main__":
    main()
