from __future__ import annotations

import argparse
import csv
from pathlib import Path
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from .db import Base, Match, Player, PlayerMatch, RankObservation, get_engine, get_session_factory
from .features import extract_player_features, millis_to_datetime
from .riot import PLATFORM_TO_REGION, RiotClient
from .cohort import discover_from_seed_matches
from .longitudinal import build_longitudinal_features, candidate_window_end_positions
from .quality import build_report, write_report
from .exploration import build_exploration, export_exploration
from .rank_tracking import (eligible_refresh_ids, latest_stored_match_id,
                            latest_rank_observation, should_capture_rank, rank_history_rows)


def get_player(session, player_id):
    player = session.get(Player, player_id)
    if not player:
        raise SystemExit(f"Player ID {player_id} does not exist")
    return player


def init_db(_args):
    Base.metadata.create_all(get_engine())
    print("Research database tables initialized.")


def add_player(args):
    platform = args.platform.upper()
    if platform not in PLATFORM_TO_REGION:
        raise SystemExit("Unsupported platform")
    region = PLATFORM_TO_REGION[platform]
    api = RiotClient()
    try:
        account = api.account_by_riot_id(region, args.game_name, args.tag_line)
    finally:
        api.close()
    puuid = account["puuid"]
    factory = get_session_factory()
    with factory.begin() as session:
        session.execute(
            insert(Player).values(
                puuid=puuid, platform=platform, regional_route=region,
                cohort_source="manual_seed",
            ).on_conflict_do_nothing(index_elements=[Player.puuid])
        )
        player = session.scalars(select(Player).where(Player.puuid == puuid)).one()
        print(f"Research player ID: {player.id}, platform: {player.platform}")


def collect_history(args):
    factory = get_session_factory()
    with factory() as session:
        player = get_player(session, args.player_id)
        puuid, region = player.puuid, player.regional_route
    api = RiotClient()
    fetched_ids = []
    try:
        for start in range(0, args.count, 100):
            page = api.ranked_match_ids(region, puuid, start=start, count=min(100, args.count - start))
            fetched_ids.extend(page)
            if len(page) < min(100, args.count - start):
                break
        new_matches = 0
        for index, match_id in enumerate(dict.fromkeys(fetched_ids), start=1):
            with factory.begin() as session:
                already = session.get(Match, match_id)
                existing_relation = session.get(PlayerMatch, (args.player_id, match_id))
                if existing_relation:
                    continue
                payload = already.payload if already else None
            if payload is None:
                payload = api.match(region, match_id)
            info = payload["info"]
            if info.get("queueId") != 420:
                continue
            features = extract_player_features(payload, puuid)
            with factory.begin() as session:
                session.execute(insert(Match).values(
                    match_id=match_id, queue_id=420,
                    start_at=millis_to_datetime(info.get("gameStartTimestamp") or info.get("gameCreation")),
                    end_at=millis_to_datetime(info.get("gameEndTimestamp")),
                    game_version=info.get("gameVersion"), payload=payload,
                ).on_conflict_do_nothing(index_elements=[Match.match_id]))
                session.execute(insert(PlayerMatch).values(
                    player_id=args.player_id,
                    match_id=match_id,
                    position=features.get("position"),
                    champion=features.get("champion"),
                    won=features.get("win"),
                    features=features,
                ).on_conflict_do_nothing(index_elements=[PlayerMatch.player_id, PlayerMatch.match_id]))
            new_matches += 1
            print(f"[{index}/{len(fetched_ids)}] Stored {match_id}")
        print(f"History listed: {len(fetched_ids)}; newly associated matches: {new_matches}")
    finally:
        api.close()


def capture_rank(args):
    factory = get_session_factory()
    with factory() as session:
        player = get_player(session, args.player_id)
        puuid, platform, region = player.puuid, player.platform, player.regional_route
    api = RiotClient()
    try:
        # Check match IDs around the snapshot to detect obvious concurrent games.
        before = api.ranked_match_ids(region, puuid, count=1)
        entries = api.ranked_entries(platform, puuid)
        observed_at = datetime.now(timezone.utc)
        after = api.ranked_match_ids(region, puuid, count=1)
        if before != after:
            raise RuntimeError("Latest ranked match changed during snapshot collection; retry later")
        solo = [e for e in entries if e.get("queueType") == "RANKED_SOLO_5x5"]
        if not solo:
            print("No current Solo/Duo rank available; no observation written.")
            return
        if len(solo) != 1:
            raise RuntimeError("Ambiguous Solo/Duo entries")
        e = solo[0]
        with factory.begin() as session:
            session.add(RankObservation(
                player_id=args.player_id, queue_type="RANKED_SOLO_5x5",
                observed_at=observed_at, tier=e["tier"],
                division=e.get("rank"), league_points=e.get("leaguePoints"),
                ranked_wins=e.get("wins"), ranked_losses=e.get("losses"),
                latest_ranked_match_id=after[0] if after else None,
                boundary_verified=False,
            ))
        print("Rank observation stored (boundary_verified=False).")
        print(f"{e['tier']} {e.get('rank')} / LP {e.get('leaguePoints')}")
    finally:
        api.close()


def status(_args):
    factory = get_session_factory()
    with factory() as session:
        player_count = session.scalar(select(func.count()).select_from(Player))
        match_count = session.scalar(select(func.count()).select_from(Match))
        obs_count = session.scalar(select(func.count()).select_from(RankObservation))
        coverage = session.execute(
            select(PlayerMatch.player_id, func.count(PlayerMatch.match_id))
            .group_by(PlayerMatch.player_id)
        ).all()
    print(f"Cohort players: {player_count}")
    print(f"Unique ranked matches: {match_count}")
    print(f"Rank observations: {obs_count}")
    print(f"Players with >=30 matches: {sum(n >= 30 for _, n in coverage)}")
    print(f"Players with >=60 matches: {sum(n >= 60 for _, n in coverage)}")
    print("Verified progression windows: not built yet")



def discover_cohort(args):
    factory = get_session_factory()
    with factory.begin() as session:
        result = discover_from_seed_matches(
            session,
            seed_player_id=args.seed_player_id,
            max_players=args.max_players,
            random_seed=args.random_seed,
        )
    print(f"Seed's stored ranked matches: {result['seed_matches']}")
    print(f"Distinct co-participant candidates: {result['distinct_candidate_puuids']}")
    print(f"Already registered candidates: {result['already_registered_candidates']}")
    print(f"New cohort registrations: {len(result['registered'])}")
    print(f"Sampling seed: {result['sampling_seed']}")
    print("New research player IDs:", [row[0] for row in result["registered"]])
    print("NOTE: Match-graph sampling is biased toward the seed's matchmaking population.")


def collect_cohort(args):
    """Collect a capped number of discovered participants; resumes via existing match cache."""
    factory = get_session_factory()
    with factory() as session:
        rows = session.execute(
            select(Player.id, func.count(PlayerMatch.match_id))
            .outerjoin(PlayerMatch, PlayerMatch.player_id == Player.id)
            .where(Player.cohort_source == "match_graph")
            .group_by(Player.id)
            .order_by(func.count(PlayerMatch.match_id), Player.id)
        ).all()
    selected = [(int(pid), int(count)) for pid, count in rows if count < args.count][:args.limit]
    if not selected:
        print("No discovered players below requested history count.")
        return
    for player_id, count in selected:
        print(f"\nCollecting player_id={player_id}; currently stored={count}", flush=True)
        try:
            collect_history(argparse.Namespace(player_id=player_id, count=args.count))
            if args.capture_rank:
                capture_rank(argparse.Namespace(player_id=player_id))
        except Exception as exc:
            print(f"Failed player_id={player_id}: {exc!r}; continuing.")


def preview_windows(args):
    """Export PAST-only features for candidate 30/30 windows; NO labels."""
    factory = get_session_factory()
    with factory() as session:
        get_player(session, args.player_id)
        rows = session.execute(
            select(Match.match_id, Match.start_at, PlayerMatch.features)
            .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
            .where(
                PlayerMatch.player_id == args.player_id,
                Match.queue_id == 420,
                Match.start_at.is_not(None),
            )
            .order_by(Match.start_at, Match.match_id)
        ).all()
    positions = candidate_window_end_positions(len(rows), args.stride)
    export = []
    for end_pos in positions:
        history = rows[end_pos - 30:end_pos]
        future = rows[end_pos:end_pos + 30]
        if len(history) != 30 or len(future) != 30:
            raise RuntimeError("Incorrect match-window bounds")
        # Do NOT allow the future feature dictionaries into this function.
        calculated = build_longitudinal_features([r.features for r in history])
        export.append({
            "research_player_id": args.player_id,
            "observed_game_end_position": end_pos,
            "history_start_utc": history[0].start_at.isoformat(),
            "history_end_utc": history[-1].start_at.isoformat(),
            "future_end_utc": future[-1].start_at.isoformat(),
            "rank_boundary_status": "UNVERIFIED",
            "progression_label": "",
            **calculated,
        })
    if not export:
        print(f"Stored matches={len(rows)}. At least 60 required for 30/30 preview.")
        return
    path = Path(args.output or f"research/reports/window_preview_player_{args.player_id}.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(export[0]))
        writer.writeheader()
        writer.writerows(export)
    print(f"Stored ranked matches: {len(rows)}")
    print(f"Candidate 30/30 windows: {len(export)} (stride={args.stride})")
    print(f"Feature-only CSV: {path.resolve()}")
    print("All progression labels are intentionally blank: historical rank endpoints unverified.")
    print("Check history completeness before calling any windows consecutive.")

def audit_quality(args):
    report = build_report(player_id=args.player_id, stride=args.stride)
    path = write_report(report, args.output)
    summary = report["summary"]
    print("RESEARCH DATA QUALITY AUDIT")
    print("=" * 50)
    for key, value in summary.items():
        print(f"{key}: {value}")
    print(f"Report: {path}")


def explore_features(args):
    rows, report = build_exploration(stride=args.stride, player_id=args.player_id)
    csv_path, json_path = export_exploration(rows, report, args.output_dir)
    print(f"Feature-only windows: {report['windows']} across {report['players']} players")
    print(f"Number of feature statistics: {len(report['feature_statistics'])}")
    print(f"CSV: {csv_path}")
    print(f"Summary: {json_path}")
    print("No rank-progression labels have been inferred or generated.")


def show_rank_history(args):
    factory = get_session_factory()
    with factory() as session:
        get_player(session, args.player_id)
        rows = rank_history_rows(session, args.player_id)
    print(f"Player {args.player_id}: {len(rows)} rank observations")
    for row in rows:
        print(f"  {row['observed_at']}  {row['tier']} {row['division']} "
              f"{row['lp']} LP  W/L {row['wins']}/{row['losses']}  "
              f"boundary_verified={row['boundary_verified']}")
    print("Observed profile changes are NOT verified match-boundary progression labels.")


def refresh_cohort(args):
    """Revisit tracked players; capture a snapshot only when newly played matches are visible."""
    factory = get_session_factory()
    with factory() as session:
        ids = eligible_refresh_ids(session, limit=args.limit, minimum_matches=args.min_matches)
    if not ids:
        print("No eligible tracked players found.")
        return
    for pid in ids:
        print(f"\nRefreshing player_id={pid}", flush=True)
        try:
            collect_history(argparse.Namespace(player_id=pid, count=args.count))
            with factory() as session:
                latest_id = latest_stored_match_id(session, pid)
                snapshot = latest_rank_observation(session, pid)
                capture = should_capture_rank(
                    last_snapshot_match_id=snapshot.latest_ranked_match_id if snapshot else None,
                    current_match_id=latest_id,
                    has_snapshot=snapshot is not None,
                    force=args.force_capture,
                )
            if capture:
                capture_rank(argparse.Namespace(player_id=pid))
            else:
                print("No new stored ranked match since latest snapshot; rank capture skipped.")
        except Exception as exc:
            print(f"Failed player_id={pid}: {exc!r}; continuing.")
    print("Snapshots are observations only: boundary_verified remains False.")



def build_win_dataset_cli(args):
    """Local auxiliary labels from FUTURE wins; never historical rank-up labels."""
    from .win_dataset import build_future_win_dataset, export_future_win_dataset
    windows, report = build_future_win_dataset(stride=args.stride, player_id=args.player_id)
    csv_path, manifest_path = export_future_win_dataset(windows, report, args.output_dir)
    print(f"Future-WIN training windows (not rank labels): {len(windows)}")
    print(f"Distinct players: {report['unique_players']}")
    print(f"Positive / negative: {report['positive_windows']} / {report['negative_windows']}")
    print(f"CSV: {csv_path}")
    print(f"Manifest: {manifest_path}")
    print("CAUTION: These are next-30 STORED-match outcomes; complete ranked history is unverified.")


def train_win_baselines_cli(args):
    """Fixed-hyperparameter sklearn models on player-disjoint, match-guarded split."""
    from .win_dataset import build_future_win_dataset, export_future_win_dataset
    try:
        from .win_training import run_win_baselines
    except ImportError as exc:
        raise SystemExit('Install ML dependencies: python -m pip install -e ".[ml-core,dev]"') from exc
    windows, manifest = build_future_win_dataset(stride=args.stride)
    csv_path, _ = export_future_win_dataset(windows, manifest, args.data_dir)
    if len({w.player_id for w in windows}) < 5:
        raise SystemExit("Need at least five eligible players for pilot evaluation. Collect more history.")
    try:
        report, report_path = run_win_baselines(
            windows, output_dir=args.output_dir, seed=args.seed
        )
    except ValueError as exc:
        raise SystemExit(f"Cannot train win baselines: {exc}") from exc
    print(f"Auxiliary WIN dataset: {csv_path}")
    print(f"Train/test players: {report['split']['train_players']} / {report['split']['test_players']}")
    print(f"Train/test windows: {report['split']['train_windows']} / {report['split']['test_windows']}")
    print(f"Train windows removed for shared match IDs: {report['split']['train_windows_removed_due_to_cross_split_shared_match_ids']}")
    print('Model                              ROC-AUC       F1      Brier')
    for name, result in report['models'].items():
        if 'skipped' in result:
            print(f"{name}: SKIPPED ({result['skipped']})")
            continue
        auc = f"{result['roc_auc']:.3f}" if result['roc_auc'] is not None else 'N/A'
        print(f"{name:34s} {auc:>7s}  {result['f1']:7.3f}  {result['brier_score']:7.3f}")
    print(f"Full evaluation: {report_path}")
    print("These models predict FUTURE WIN MAJORITY, NOT rank or skill progression.")


def stability_win_baselines_cli(args):
    """Repeated descriptive holdout evaluation of future-win baselines."""
    from .win_dataset import build_future_win_dataset
    try:
        from .win_stability import run_win_stability
    except ImportError as exc:
        raise SystemExit('Install ML dependencies: python -m pip install -e "[ml-core,dev]"') from exc
    windows, manifest = build_future_win_dataset(stride=args.stride)
    try:
        report, path = run_win_stability(
            windows,
            n_splits=args.splits,
            seed_start=args.seed_start,
            output_dir=args.output_dir,
        )
    except ValueError as exc:
        raise SystemExit(f"Stability analysis cannot run: {exc}") from exc
    print(f"Auxiliary future-WIN data: {len(windows)} windows, {manifest['unique_players']} players")
    print(f"Evaluated splits: {report['completed_splits']} / {report['requested_splits']}")
    print('Model                              Median AUC   P10 AUC   P90 AUC')
    for name, entry in report['model_summary'].items():
        auc = entry['roc_auc']
        if auc['n']:
            print(f"{name:34s} {auc['median']:9.3f} {auc['p10']:9.3f} {auc['p90']:9.3f}")
        else:
            print(f"{name:34s} N/A")
    comparison = report['paired_comparison']
    print(f"Longitudinal vs static logistic: ahead in {comparison['longitudinal_auc_greater_than_static_splits']} / {report['completed_splits']} evaluated splits")
    print(f"Detailed report: {path}")
    print('DESCRIPTIVE pilot evaluation only: NOT rank progression, confidence intervals, or independent trials.')


def audit_team_coverage_cli(args):
    from .team_readiness import audit_team_coverage
    report, csv_path, json_path = audit_team_coverage(
        min_history=args.min_history,
        target_history=args.target_history,
        output_dir=args.output_dir,
    )
    print("PRE-MATCH TEAM-HISTORY COVERAGE (NOT SKILL / TEAM QUALITY)")
    for key, value in report.items():
        if key not in ("warning", "generated_at_utc"):
            print(f"{key}: {value}")
    print(f"Per-observation CSV: {csv_path}")
    print(f"Summary: {json_path}")
    print(report["warning"])


def preview_skill_features_cli(args):
    from .team_readiness import preview_cohort_skill_features
    count, path = preview_cohort_skill_features(
        history=args.history, min_history=args.min_history, output_dir=args.output_dir
    )
    print(f"Players with sufficient stored history: {count}")
    print(f"Descriptive player features: {path}")
    print("These are NOT learned 1-10 skill scores; scores require validated calibration.")


def discover_coverage_cohort_cli(args):
    from .team_readiness import discover_coverage_cohort
    rows = discover_coverage_cohort(limit=args.limit, min_appearances=args.min_appearances)
    print(f"New real participants registered: {len(rows)}")
    print("Research player ID / appearances in stored matches:")
    for player_id, count in rows:
        print(f"{player_id}: {count}")
    print("Run collect-cohort for their ranked match histories (Riot rate limits apply).")



def backfill_team_history_cli(args):
    from .team_backfill import backfill_team_history
    try:
        report, path = backfill_team_history(
            sample_matches=args.sample_matches,
            history=args.history,
            min_history=args.min_history,
            seed=args.seed,
            focal_player_id=args.focal_player_id,
            max_api_requests=args.max_api_requests,
            output_dir=args.output_dir,
            dry_run=args.dry_run,
            reset_selection=args.reset_selection,
        )
    except ValueError as exc:
        raise SystemExit(f"Team backfill: {exc}") from exc
    print("TEAM CONTEXT PRE-MATCH HISTORY BACKFILL")
    print(f"Selected target matches: {report['coverage']['anchors_selected']}")
    print(f"Completed participant history lists: {report['match_lists_completed']} / {report['total_participant_anchor_pairs']}")
    print(f"API operations this run: {report['api_operations_used_this_run']}")
    print(f"New cached match payloads: {report['new_match_payloads_stored_this_run']}")
    print(f"Targets with all ten having 20+ earlier games: {report['coverage']['focal_with_all_ten_ge_min']}")
    print(f"Report: {path}")
    if report['last_error']:
        print(f"API error (checkpoint preserved): {report['last_error']}")
    print("This does NOT compute validated skill scores or good/bad team labels.")


def preview_net_impact_cli(args):
    from .net_impact import preview_net_impact
    try:
        result, path = preview_net_impact(
            match_id=args.match_id,
            timeline_path=args.timeline_file,
            output_dir=args.output_dir,
        )
    except ValueError as exc:
        raise SystemExit(f"Net Impact: {exc}") from exc
    print(f"Match: {result['match_id']}")
    print(f"Source algorithm: {result['method_version']}")
    print("Participant   Team     Role          Net    Positive    Negative")
    for row in result["participants"]:
        print(f"{row['participant_id']:11d} {row['team_id']:6d} "
              f"{str(row['role'] or ''):12.12s} {row['net_impact']:6.1f} "
              f"{row['positive_impact_total']:11.1f} {row['negative_impact_total']:11.1f}")
    print(f"Saved: {path}")
    print("Warning: these are in-match heuristic scores, not learned skill or luck percentages.")


def historical_impact_cli(args):
    from .historical_impact import collect_historical_impact
    try:
        report, csv_path = collect_historical_impact(
            backfill_dir=args.backfill_dir, history=args.history,
            min_history=args.min_history, match_id=args.match_id,
            max_api_requests=args.max_api_requests, output_dir=args.output_dir,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        raise SystemExit(f"Historical impact: {exc}") from exc
    print("PRE-MATCH HISTORICAL NET IMPACT (NOT A SKILL SCORE)")
    print(f"Targets: {', '.join(report['target_matches'])}")
    print(f"Previous games requested per player: {report['history_requested_per_player']}")
    print(f"Unique historical matches scored: {report['unique_historical_impact_cached']} / {report['unique_historical_matches_needed']}")
    print(f"Participant profiles complete: {report['player_target_profiles_complete_impact']} / {report['player_target_profiles']}")
    print(f"Fully profiled target matches: {report['targets_with_all_ten_complete_impact']}")
    print(f"API operations this run: {report['api_operations_this_run']}")
    print(f"CSV: {csv_path}")
    if report['last_error']:
        print(f"Stopped safely after error: {report['last_error']}")
    print("No validated player skill, matchmaking fairness, or team impact percentages calculated.")



def audit_historical_impact_cli(args):
    from .impact_audit import audit_historical_impact
    try:
        report, path = audit_historical_impact(
            input_csv=args.input_csv, history=args.history,
            output_dir=args.output_dir, impact_cache_dir=args.impact_cache_dir,
        )
    except ValueError as exc:
        raise SystemExit(f"Historical impact audit: {exc}") from exc
    print("HISTORICAL NET IMPACT FEATURE AUDIT (NOT SKILL RATINGS)")
    print(f"Target matches: {report['target_match_count']}")
    print(f"Complete player profiles: {report['complete_profiles']} / {report['participant_profiles']}")
    print(f"Profiles missing duration-normalized impact: {report['profiles_with_missing_duration_normalization']}")
    print(f"Profiles with fewer than 5 previous games in target role: {report['profiles_with_fewer_than_5_same_role_games']}")
    print(f"Historical player-game observations: {report['historical_player_match_observations_unique']} (not independent)")
    print(f"Historical Net Impact in wins: {report['mean_net_impact_in_historical_wins']}")
    print(f"Historical Net Impact in losses: {report['mean_net_impact_in_historical_losses']}")
    print("Team previews (descriptive historical averages, not team quality):")
    for team in report['descriptive_team_previews']:
        print(f"  {team['target_match_id']} team {team['team_id']}: "
              f"Impact {team['descriptive_average_historical_net_impact']}, "
              f"past win rate {team['descriptive_average_historical_win_rate']}")
    print(f"Reports: {path.parent}")
    print("No Riot API requests, validated skill scores, or good/bad team labels.")



def build_strength_foundation_cli(args):
    from .strength_foundation import build_strength_foundation
    try:
        result, path = build_strength_foundation(
            input_csv=args.input_csv, history=args.history,
            impact_cache_dir=args.impact_cache_dir, output_dir=args.output_dir,
            min_duration_fraction=args.min_duration_fraction,
            role_prior_games=args.role_prior_games,
        )
    except ValueError as exc:
        raise SystemExit(f"Player strength foundation: {exc}") from exc
    print("PRE-MATCH PLAYER STRENGTH FEATURE FOUNDATION (NOT 1-10 SKILL SCORES)")
    print(f"Independent target matches: {result['target_matches']}")
    print(f"Complete historical profiles: {result['completed_profiles']} / {result['participant_profiles']}")
    print(f"Profiles with acceptable duration coverage: {result['duration_quality_pass_profiles']} / {result['participant_profiles']}")
    print(f"Invalid duration instances / unique games: {result['invalid_duration_profile_match_instances']} / {result['invalid_duration_unique_match_ids']}")
    print(f"Profiles with fewer than five target-role games: {result['roles_with_under_five_prior_games']}")
    print(f"Focal teammate/opponent comparisons: {result['focal_contexts']}")
    print(f"Model training readiness: {result['model_training_readiness']}")
    print(f"Reports: {path.parent}")
    print("Zero Riot API calls or database writes; no trained scores or good/bad-team labels.")

def conventional_baseline_cli(args):
    from .conventional_baseline import build_conventional_baseline
    try:
        r, path = build_conventional_baseline(
            backfill_dir=args.backfill_dir, history=args.history,
            output_dir=args.output_dir, match_id=args.match_id,
            min_duration_fraction=args.min_duration_fraction,
            role_prior_games=args.role_prior_games)
    except ValueError as exc:
        raise SystemExit(f"Conventional baseline: {exc}") from exc
    print("CONVENTIONAL PRE-MATCH TEAM BASELINE — NOT A SKILL RATING")
    print(f"Eligible targets: {r['unique_target_matches']}")
    print(f"Complete player profiles: {r['complete_player_profiles']} / {r['player_profiles']}")
    print(f"Fully covered target matches: {r['fully_covered_target_matches']}")
    print(f"Unique prior matches reused: {r['unique_historical_matches_used']}")
    print(f"Duration quality profiles: {r['duration_quality_pass_profiles']}")
    print(f"Focal contexts: {r['focal_contexts']}")
    print(f"Output: {path.parent}")
    print("No Riot API calls, DB writes, trained skill scores, or good/bad team labels.")


def check_conventional_rules_cli(args):
    from .conventional_baseline import check_rules
    try:
        r, path = check_rules(feature_dir=args.feature_dir)
    except (ValueError, FileNotFoundError) as exc:
        raise SystemExit(f"Rule check: {exc}") from exc
    print("HISTORICAL WIN-RATE DIRECTION CHECK — DESCRIPTIVE, NOT HELD-OUT")
    for name, v in r['rules'].items():
        print(f"{name}: {v['correct']} / {v['non_tied_evaluable']} non-tied correct; "
              f"ties={v['ties']} missing={v['missing']}")
    print(f"Report: {path}")
    print(r['interpretation'])


def main():
    parser = argparse.ArgumentParser(description="Independent DiffTheory progression research")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db")
    player_p = sub.add_parser("add-player")
    player_p.add_argument("--game-name", required=True)
    player_p.add_argument("--tag-line", required=True)
    player_p.add_argument("--platform", default="EUW1")
    history_p = sub.add_parser("collect-history")
    history_p.add_argument("--player-id", type=int, required=True)
    history_p.add_argument("--count", type=int, default=100)
    rank_p = sub.add_parser("capture-rank")
    rank_p.add_argument("--player-id", type=int, required=True)
    sub.add_parser("status")
    discover_p = sub.add_parser("discover-cohort")
    discover_p.add_argument("--seed-player-id", type=int, required=True)
    discover_p.add_argument("--max-players", type=int, default=20)
    discover_p.add_argument("--random-seed", type=int, default=42)
    collect_p = sub.add_parser("collect-cohort")
    collect_p.add_argument("--limit", type=int, default=3)
    collect_p.add_argument("--count", type=int, default=100)
    collect_p.add_argument("--capture-rank", action="store_true")
    preview_p = sub.add_parser("preview-windows")
    preview_p.add_argument("--player-id", type=int, required=True)
    preview_p.add_argument("--stride", type=int, default=10)
    preview_p.add_argument("--output", default=None)
    quality_p = sub.add_parser("audit-quality", help="Read-only match-feature and label-readiness audit")
    quality_p.add_argument("--player-id", type=int, default=None)
    quality_p.add_argument("--stride", type=int, default=10)
    quality_p.add_argument("--output", default="research/reports/quality_audit.json")
    exploration_p = sub.add_parser("explore-features", help="Read-only EDA of unlabeled 30-match features")
    exploration_p.add_argument("--player-id", type=int, default=None)
    exploration_p.add_argument("--stride", type=int, default=10)
    exploration_p.add_argument("--output-dir", default="research/reports")
    rank_history_p = sub.add_parser("rank-history", help="Display observed rank snapshots without inferring labels")
    rank_history_p.add_argument("--player-id", type=int, required=True)
    refresh_p = sub.add_parser("refresh-cohort", help="Recollect recent ranked history and snapshot when new games are visible")
    refresh_p.add_argument("--limit", type=int, default=10)
    refresh_p.add_argument("--min-matches", type=int, default=60)
    refresh_p.add_argument("--count", type=int, default=150)
    refresh_p.add_argument("--force-capture", action="store_true", help="Also capture if no new match; useful to investigate stale rank updates")
    win_dataset_p = sub.add_parser(
        "build-win-dataset", help="Build auxiliary next-30-STORED-games win labels (NOT rank labels)"
    )
    win_dataset_p.add_argument("--stride", type=int, default=10)
    win_dataset_p.add_argument("--player-id", type=int, default=None)
    win_dataset_p.add_argument("--output-dir", default="research/data")
    win_train_p = sub.add_parser(
        "train-win-baselines", help="Pilot future-win models with player-disjoint match-guarded holdout"
    )
    win_train_p.add_argument("--stride", type=int, default=10)
    win_train_p.add_argument("--seed", type=int, default=42)
    win_train_p.add_argument("--data-dir", default="research/data")
    win_train_p.add_argument("--output-dir", default="research/reports/win_baselines")
    stability_p = sub.add_parser(
        "stability-win-baselines",
        help="Repeated player-disjoint evaluations of auxiliary future-win models",
    )
    stability_p.add_argument("--stride", type=int, default=10)
    stability_p.add_argument("--splits", type=int, default=20)
    stability_p.add_argument("--seed-start", type=int, default=42)
    stability_p.add_argument("--output-dir", default="research/reports/win_stability")
    team_p = sub.add_parser("audit-team-coverage", help="Check pre-match history available for all ten participants")
    team_p.add_argument("--min-history", type=int, default=20)
    team_p.add_argument("--target-history", type=int, default=50)
    team_p.add_argument("--output-dir", default="research/reports/team_coverage")
    score_p = sub.add_parser("preview-skill-features", help="Export last-50 player features; not validated skill ratings")
    score_p.add_argument("--history", type=int, default=50)
    score_p.add_argument("--min-history", type=int, default=20)
    score_p.add_argument("--output-dir", default="research/reports/team_coverage")
    coverage_p = sub.add_parser("discover-coverage-cohort", help="Register frequently seen PUUIDs from cached match graph")
    coverage_p.add_argument("--limit", type=int, default=20)
    coverage_p.add_argument("--min-appearances", type=int, default=2)
    backfill_p = sub.add_parser(
        "backfill-team-history",
        help="Bounded, resumable Riot history backfill for all 10 participants in sampled matches",
    )
    backfill_p.add_argument("--sample-matches", type=int, default=25)
    backfill_p.add_argument("--history", type=int, default=20,
                            help="Previous ranked matches per participant (suggest 20 pilot, then 50)")
    backfill_p.add_argument("--min-history", type=int, default=20)
    backfill_p.add_argument("--seed", type=int, default=42)
    backfill_p.add_argument("--focal-player-id", type=int, default=None)
    backfill_p.add_argument("--max-api-requests", type=int, default=100)
    backfill_p.add_argument("--output-dir", default="research/reports/team_backfill")
    backfill_p.add_argument("--dry-run", action="store_true")
    backfill_p.add_argument("--reset-selection", action="store_true")
    impact_p = sub.add_parser(
        "preview-net-impact",
        help="Calculate original DiffTheory impact heuristic for 10 players using a Riot timeline",
    )
    impact_p.add_argument("--match-id", required=True)
    impact_p.add_argument("--timeline-file", default=None,
                          help="Optional saved Riot Match-V5 timeline JSON; avoids API call")
    impact_p.add_argument("--output-dir", default="research/reports/net_impact")
    historical_p = sub.add_parser(
        "build-historical-impact",
        help="Cache earlier-match Net Impact and export historical participant features (not skill ratings)",
    )
    historical_p.add_argument("--backfill-dir", default="research/reports/team_backfill_pilot")
    historical_p.add_argument("--match-id", default=None, help="Optional fully covered target match ID")
    historical_p.add_argument("--history", type=int, default=20)
    historical_p.add_argument("--min-history", type=int, default=20)
    historical_p.add_argument("--max-api-requests", type=int, default=20)
    historical_p.add_argument("--output-dir", default="research/reports/historical_impact_pilot")
    historical_p.add_argument("--dry-run", action="store_true")
    impact_audit_p = sub.add_parser(
        "audit-historical-impact",
        help="Read-only check of Net Impact, role experience, duration and historical win/loss association",
    )
    impact_audit_p.add_argument("--input-csv", default="research/reports/historical_impact_pilot/historical_player_impact.csv")
    impact_audit_p.add_argument("--history", type=int, default=20)
    impact_audit_p.add_argument("--impact-cache-dir", default="research/reports/historical_impact_pilot/match_cache")
    impact_audit_p.add_argument("--output-dir", default="research/reports/impact_feature_audit")
    strength_p = sub.add_parser(
        "build-strength-foundation",
        help="Create pre-match conventional+Net Impact feature dataset; no skill scores or API calls",
    )
    strength_p.add_argument("--input-csv", default="research/reports/historical_impact_pilot/historical_player_impact.csv")
    strength_p.add_argument("--history", type=int, default=20)
    strength_p.add_argument("--impact-cache-dir", default="research/reports/historical_impact_pilot/match_cache")
    strength_p.add_argument("--output-dir", default="research/reports/strength_foundation")
    strength_p.add_argument("--min-duration-fraction", type=float, default=.8)
    strength_p.add_argument("--role-prior-games", type=float, default=10.)
    baseline_p = sub.add_parser(
        "build-conventional-baseline",
        help="No-API, pre-match historical player/team/focal baseline for covered target matches")
    baseline_p.add_argument("--backfill-dir", default="research/reports/team_backfill_25")
    baseline_p.add_argument("--history", type=int, default=20)
    baseline_p.add_argument("--match-id", default=None)
    baseline_p.add_argument("--output-dir", default="research/reports/conventional_baseline")
    baseline_p.add_argument("--min-duration-fraction", type=float, default=.8)
    baseline_p.add_argument("--role-prior-games", type=float, default=10.)
    check_p = sub.add_parser(
        "check-conventional-rules",
        help="Exploratory, in-sample check of two prespecified historical-win-rate direction rules")
    check_p.add_argument("--feature-dir", default="research/reports/conventional_baseline")
    args = parser.parse_args()
    {"init-db": init_db, "add-player": add_player, "collect-history": collect_history,
     "capture-rank": capture_rank, "status": status,
     "discover-cohort": discover_cohort, "collect-cohort": collect_cohort,
     "preview-windows": preview_windows, "audit-quality": audit_quality,
     "explore-features": explore_features, "rank-history": show_rank_history,
     "refresh-cohort": refresh_cohort,
     "build-win-dataset": build_win_dataset_cli,
     "train-win-baselines": train_win_baselines_cli,
     "stability-win-baselines": stability_win_baselines_cli,
     "audit-team-coverage": audit_team_coverage_cli,
     "preview-skill-features": preview_skill_features_cli,
     "discover-coverage-cohort": discover_coverage_cohort_cli,
     "backfill-team-history": backfill_team_history_cli,
     "preview-net-impact": preview_net_impact_cli,
     "build-historical-impact": historical_impact_cli,
     "audit-historical-impact": audit_historical_impact_cli,
     "build-strength-foundation": build_strength_foundation_cli,
     "build-conventional-baseline": conventional_baseline_cli,
     "check-conventional-rules": check_conventional_rules_cli}[args.command](args)


if __name__ == "__main__":
    main()
