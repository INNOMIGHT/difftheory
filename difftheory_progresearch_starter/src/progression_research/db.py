from __future__ import annotations

import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer,
    String, UniqueConstraint, create_engine
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Player(Base):
    __tablename__ = "players"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    puuid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(8), nullable=False)
    regional_route: Mapped[str] = mapped_column(String(12), nullable=False)
    cohort_source: Mapped[str] = mapped_column(String(64), nullable=False, default="manual_seed")
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Match(Base):
    __tablename__ = "matches"
    match_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    queue_id: Mapped[int] = mapped_column(Integer, nullable=False)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    game_version: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class PlayerMatch(Base):
    __tablename__ = "player_matches"
    player_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("players.id"), primary_key=True)
    match_id: Mapped[str] = mapped_column(String(40), ForeignKey("matches.match_id"), primary_key=True)
    position: Mapped[str | None] = mapped_column(String(24))
    champion: Mapped[str | None] = mapped_column(String(80))
    won: Mapped[bool | None] = mapped_column(Boolean)
    features: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (Index("ix_player_matches_player", "player_id", "match_id"),)


class RankObservation(Base):
    __tablename__ = "rank_observations"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    player_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("players.id"), nullable=False)
    queue_type: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tier: Mapped[str] = mapped_column(String(24), nullable=False)
    division: Mapped[str | None] = mapped_column(String(8))
    league_points: Mapped[int | None] = mapped_column(Integer)
    ranked_wins: Mapped[int | None] = mapped_column(Integer)
    ranked_losses: Mapped[int | None] = mapped_column(Integer)
    # Only a reference to the latest match visible at observation time,
    # NOT proof of rank immediately after that match.
    latest_ranked_match_id: Mapped[str | None] = mapped_column(String(40))
    boundary_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="riot_league_v4")
    __table_args__ = (
        Index("ix_rank_observation_player_time", "player_id", "observed_at"),
    )


def get_engine():
    url = os.getenv("RESEARCH_DATABASE_URL")
    if not url:
        raise RuntimeError("Set RESEARCH_DATABASE_URL in .env")
    return create_engine(url, pool_pre_ping=True)


def get_session_factory():
    return sessionmaker(bind=get_engine(), expire_on_commit=False)
