#!/usr/bin/env python3
"""DiffTheory v1.5: local LeagueData integrity and observed-history coverage audit.
Run from research project root. No PostgreSQL connection or Riot API calls.
Candidate match keys are NOT verified Riot match IDs. No player identifiers exported.
"""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def audit(data_dir, output_dir, memory, threads, hash_files=False):
    import duckdb
    files = sorted(data_dir.rglob('*.parquet'))
    if not files:
        raise SystemExit(f'No Parquet files in {data_dir}')
    output_dir.mkdir(parents=True, exist_ok=True)
    spill = output_dir / 'duckdb_tmp'
    spill.mkdir(exist_ok=True)
    con = duckdb.connect()
    def q(sql, args=None):
        cur = con.execute(sql, args or [])
        cols = [x[0] for x in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    def one(sql):
        return q(sql)[0]
    def step(s):
        print(s, flush=True)
    def quote(s):
        return "'" + str(s).replace("'", "''") + "'"
    try:
        con.execute(f'SET memory_limit={quote(memory)}')
        con.execute(f'SET threads={int(threads)}')
        con.execute(f'SET temp_directory={quote(spill.resolve())}')
        con.execute('SET preserve_insertion_order=false')
        # Read exactly the explicitly enumerated input files, not hidden caches.
        sources = '[' + ','.join(quote(f.resolve()) for f in files) + ']'
        step('1/5 Reading only audit columns from local Parquet files')
        con.execute(f'''CREATE TABLE p AS SELECT
            "Unnamed: 0" AS source_idx, puuid AS player,
            gameStartTimestamp AS start_ms, gameDuration AS duration_s,
            gameVersion AS version, participantId AS slot, teamId AS team,
            win AS won, teamPosition AS role, is_in_reference_sample AS ref
            FROM read_parquet({sources}, union_by_name=true)''')
        raw = one('''SELECT count(*) AS "rows", count(DISTINCT player) AS unique_players,
            count(*) FILTER (WHERE player IS NULL OR trim(player)='') AS missing_player_rows,
            count(DISTINCT source_idx) AS distinct_source_indices,
            count(*) FILTER (WHERE source_idx IS NULL) AS missing_source_index_rows,
            min(start_ms) AS min_start_ms, max(start_ms) AS max_start_ms,
            min(duration_s) AS min_duration_seconds, max(duration_s) AS max_duration_seconds,
            count(*) FILTER (WHERE ref) AS reference_rows,
            count(DISTINCT player) FILTER (WHERE ref) AS reference_players,
            count(*) FILTER (WHERE ref IS NULL) AS missing_reference_flags
            FROM p''')
        reference_flag_conflicts = one('''SELECT count(*) AS players FROM
          (SELECT player FROM p WHERE player IS NOT NULL GROUP BY player
           HAVING count(DISTINCT ref)>1)''')['players']
        step('2/5 Reconstructing candidate matches and checking complete rosters')
        con.execute('''CREATE TABLE candidates AS
        WITH g AS (SELECT start_ms,duration_s,version,
          count(*) AS n, count(DISTINCT player) AS players,
          count(*) FILTER (WHERE player IS NULL OR trim(player)='') AS missing_players,
          count(DISTINCT slot) AS slots,min(slot) AS min_slot,max(slot) AS max_slot,
          count(*) FILTER (WHERE team=100) AS blue,
          count(*) FILTER (WHERE team=200) AS red,
          count(won) AS labels,
          count(*) FILTER (WHERE won AND team=100) AS blue_wins,
          count(*) FILTER (WHERE won AND team=200) AS red_wins,
          count(DISTINCT role) FILTER (WHERE team=100 AND role IN ('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')) AS blue_roles,
          count(DISTINCT role) FILTER (WHERE team=200 AND role IN ('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')) AS red_roles,
          count(DISTINCT source_idx) AS index_count,min(source_idx) AS min_index,max(source_idx) AS max_index
          FROM p GROUP BY start_ms,duration_s,version)
        SELECT *, row_number() OVER (ORDER BY start_ms,duration_s,version) AS candidate_id,
          coalesce(start_ms BETWEEN 1577836800000 AND 1893456000000
            AND duration_s BETWEEN 1 AND 86400 AND version IS NOT NULL AND trim(version)<>''
            AND n=10 AND players=10 AND missing_players=0
            AND slots=10 AND min_slot=1 AND max_slot=10 AND blue=5 AND red=5
            AND labels=10 AND ((blue_wins=5 AND red_wins=0) OR (blue_wins=0 AND red_wins=5)),false) AS valid,
          blue_roles=5 AND red_roles=5 AS roles_complete,
          coalesce(index_count=10 AND max_index-min_index=9,false) AS index_contiguous
        FROM g''')
        candidate_summary = one('''SELECT count(*) AS candidate_groups,
          count(*) FILTER (WHERE valid) AS structurally_valid_groups,
          count(*) FILTER (WHERE NOT valid) AS rejected_groups,
          coalesce(sum(n) FILTER (WHERE NOT valid),0)::BIGINT AS rejected_rows,
          count(*) FILTER (WHERE n<10) AS undersized_groups,
          count(*) FILTER (WHERE n>10) AS oversized_groups,
          count(*) FILTER (WHERE n=10 AND NOT valid) AS ten_row_invalid_groups,
          count(*) FILTER (WHERE valid AND roles_complete) AS valid_with_complete_roles,
          count(*) FILTER (WHERE valid AND index_contiguous) AS valid_with_contiguous_source_indices,
          count(*) FILTER (WHERE n=10 AND players<>10) AS ten_row_duplicate_or_missing_player_groups,
          count(*) FILTER (WHERE n=10 AND (slots<>10 OR min_slot<>1 OR max_slot<>10)) AS ten_row_bad_slot_groups
          FROM candidates''')
        timestamp_collisions = one('''SELECT count(*) AS timestamps_with_multiple_candidate_keys,
          coalesce(sum(n),0)::BIGINT AS groups_at_shared_timestamps FROM
          (SELECT start_ms,count(*) AS n FROM candidates WHERE start_ms IS NOT NULL
           GROUP BY start_ms HAVING count(*)>1)''')
        group_sizes = q('SELECT n AS rows_per_candidate,count(*) AS groups FROM candidates GROUP BY n ORDER BY n')
        con.execute('''CREATE TABLE roster AS SELECT c.candidate_id,p.player,p.start_ms,
          p.start_ms+1000*p.duration_s+1000 AS end_ms,p.team,p.slot,p.role,p.ref,p.won
          FROM p JOIN candidates c USING(start_ms,duration_s,version) WHERE c.valid''')
        con.execute('DROP TABLE p')
        step('3/5 Detecting conflicting overlapping histories')
        # Conservative completion bound: duration seconds plus one second.
        # Exclude BOTH sides of a conflict, including nested intervals.
        con.execute('''CREATE TABLE conflicts AS SELECT DISTINCT candidate_id FROM (
          SELECT candidate_id,start_ms,end_ms,
          max(end_ms) OVER(PARTITION BY player ORDER BY start_ms,candidate_id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS earlier_end,
          lead(start_ms) OVER(PARTITION BY player ORDER BY start_ms,candidate_id) AS next_start
          FROM roster) WHERE earlier_end>=start_ms OR next_start<=end_ms''')
        conflict_count = one('SELECT count(*) AS n FROM conflicts')['n']
        con.execute('''CREATE TABLE clean AS SELECT r.* FROM roster r
          ANTI JOIN conflicts c USING(candidate_id)''')
        con.execute('DROP TABLE roster')
        clean_summary = one('''SELECT count(*) AS player_rows,count(DISTINCT player) AS unique_players,
          count(DISTINCT candidate_id) AS matches,
          count(DISTINCT candidate_id) FILTER (WHERE ref) AS matches_with_reference_player,
          count(DISTINCT player) FILTER (WHERE ref) AS reference_players,
          min(start_ms) AS min_start_ms,max(start_ms) AS max_start_ms FROM clean''')
        report = {'experiment':'V1_5_LEAGUEDATA_INTEGRITY_AND_COVERAGE_AUDIT',
          'duckdb_version':duckdb.__version__, 'raw':raw,
          'players_with_inconsistent_reference_flag':reference_flag_conflicts,
          'candidate_key':['gameStartTimestamp','gameDuration','gameVersion'],
          'candidate_integrity':candidate_summary,'timestamp_collision_diagnostics':timestamp_collisions,
          'candidate_group_sizes':group_sizes,'overlap_conflict_matches_excluded':conflict_count,
          'retained_structural_candidates':clean_summary}
        if clean_summary['matches']:
            step('4/5 Measuring strictly earlier observed histories (including frozen training coverage)')
            cuts=one('''SELECT quantile_disc(start_ms,0.70) AS train_cutoff_ms,
              quantile_disc(start_ms,0.85) AS test_cutoff_ms FROM
              (SELECT DISTINCT candidate_id,start_ms FROM clean)''')
            cutoff=int(cuts['train_cutoff_ms']); test_cutoff=int(cuts['test_cutoff_ms'])
            # Start events sort before end events at the same timestamp: strict end < start.
            con.execute(f'''CREATE TABLE histories AS WITH events AS (
              SELECT player,candidate_id,start_ms AS event_ms,0 AS kind FROM clean
              UNION ALL SELECT player,candidate_id,end_ms AS event_ms,1 AS kind FROM clean
            ), running AS (SELECT *,
              sum(kind) OVER w AS prior_games,
              sum(CASE WHEN kind=1 AND event_ms<{cutoff} THEN 1 ELSE 0 END) OVER w AS prior_training_games
              FROM events WINDOW w AS (PARTITION BY player ORDER BY event_ms,kind,candidate_id
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))
              SELECT c.*,r.prior_games,r.prior_training_games FROM running r
              JOIN clean c USING(player,candidate_id) WHERE r.kind=0''')
            con.execute('''CREATE TABLE coverage AS SELECT candidate_id,min(start_ms) AS start_ms,
              min(prior_games) AS min_prior,min(prior_training_games) AS min_frozen_prior,
              count(*) FILTER (WHERE ref) AS reference_players
              FROM histories GROUP BY candidate_id''')
            con.execute(f'''CREATE VIEW split_coverage AS SELECT *,CASE
              WHEN start_ms<{cutoff} THEN 'train_period'
              WHEN start_ms<{test_cutoff} THEN 'validation_period'
              ELSE 'test_period' END AS period FROM coverage''')
            thresholds=(1,5,10,20,50,100)
            expressions=', '.join(f'count(*) FILTER (WHERE min_prior>={n}) AS all_ten_ge_{n}' for n in thresholds)
            frozen=', '.join(f'count(*) FILTER (WHERE min_frozen_prior>={n}) AS all_ten_frozen_ge_{n}' for n in thresholds)
            report['split_cutoffs']=cuts
            report['rolling_coverage_all']=one(f'SELECT count(*) AS matches,{expressions} FROM coverage')
            report['rolling_and_frozen_coverage_by_period']=q(f'SELECT period,count(*) AS matches,{expressions},{frozen} FROM split_coverage GROUP BY period ORDER BY min(start_ms)')
            report['reference_match_coverage']=one(f'SELECT count(*) AS matches,{expressions} FROM coverage WHERE reference_players>0')
            report['reference_player_followup']=q('''WITH counts AS (
              SELECT player,count(*) AS target_games FROM histories h JOIN coverage c USING(candidate_id)
              WHERE h.ref AND c.min_prior>=20 GROUP BY player)
              SELECT count(*) AS reference_players_with_eligible_target,
                count(*) FILTER (WHERE target_games>=20) AS with_20_eligible_targets,
                count(*) FILTER (WHERE target_games>=50) AS with_50_eligible_targets,
                count(*) FILTER (WHERE target_games>=100) AS with_100_eligible_targets FROM counts''')[0]
            report['weekly_coverage']=q('''SELECT strftime(to_timestamp(start_ms/1000.0) AT TIME ZONE 'UTC','%Y-%W') AS utc_week,
                count(*) AS matches,count(*) FILTER (WHERE min_prior>=20) AS all_ten_ge_20,
                count(*) FILTER (WHERE min_prior>=50) AS all_ten_ge_50
                FROM coverage GROUP BY utc_week ORDER BY utc_week''')
        step('5/5 Writing aggregate audit report (no player IDs)')
        manifest=[]
        for f in files:
            item={'path':str(f.relative_to(data_dir)), 'size_bytes':f.stat().st_size}
            if hash_files:
                h=hashlib.sha256()
                with f.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(8*1024*1024),b''): h.update(chunk)
                item['sha256']=h.hexdigest()
            manifest.append(item)
        report['input_files']=manifest
        report['limitations']=[
            'Candidate keys are not verified official match IDs; structural checks cannot rule out all collisions or corruption.',
            'Incomplete, duplicate or overlapping candidate groups excluded rather than guessed or repaired.',
            'End time is estimated from reported start plus duration plus a one-second safety margin; exact end timestamps unavailable.',
            'Only retained complete candidate games count toward prior history; chronological completeness is not established.',
            'Train/validation/test cutoffs are provisional chronological diagnostics, not fitted models or certified independent splits.',
            'Dataset excludes short games and oversamples active reference players; historical elo is not a match-time rank label.',
            'No matchmaking fairness, calibrated skill or causal percentages inferred.' ]
        report['api_calls']=0; report['postgres_writes']=0
        dest=output_dir/'league_data_audit.json'
        tmp=dest.with_suffix('.json.tmp'); tmp.write_text(json.dumps(report,indent=2,default=str)+'\n'); tmp.replace(dest)
        print(json.dumps(report,indent=2,default=str)); print(f'\nReport: {dest.resolve()}')
        return report
    finally:
        con.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,default=Path('research/data/league_data_2024'))
    parser.add_argument('--output-dir',type=Path,default=Path('research/reports/league_data_audit'))
    parser.add_argument('--memory',default='8GB')
    parser.add_argument('--threads',type=int,default=4)
    parser.add_argument('--hash-files',action='store_true')
    a=parser.parse_args()
    if a.threads<1: parser.error('--threads must be positive')
    audit(a.data_dir,a.output_dir,a.memory,a.threads,a.hash_files)

if __name__=='__main__': main()
