#!/usr/bin/env python3
"""Exploratory selection-only diagnostics; no fitting or calibration/test labels."""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

DEFAULT_FEATURES = Path('research/reports/league_data_features_v1_6')
DEFAULT_MODELS = Path('research/reports/league_data_models_v1_7')
DEFAULT_OUT = Path('research/reports/league_data_diagnostics_v1_8')


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def per_match_loss(y, p):
    y, p = np.asarray(y), np.asarray(p, dtype=float)
    if y.shape != p.shape or not np.isin(y, [0, 1]).all() or not np.isfinite(p).all() or np.any((p < 0) | (p > 1)):
        raise ValueError('Invalid outcomes/probabilities')
    p = np.clip(p, np.finfo(float).eps, 1 - np.finfo(float).eps)
    return -np.where(y == 1, np.log(p), np.log1p(-p))


def paired_block_bootstrap(delta, timestamps, hours, draws=5000, seed=42):
    """Resample nonempty aligned UTC time blocks, not independent match rows."""
    delta, timestamps = np.asarray(delta, float), np.asarray(timestamps, dtype=np.int64)
    if delta.ndim != 1 or delta.shape != timestamps.shape or not len(delta) or not np.isfinite(delta).all() or hours < 1 or draws < 1:
        raise ValueError('Invalid bootstrap inputs')
    blocks = timestamps // (hours * 3600000)
    ids, idx = np.unique(blocks, return_inverse=True)
    counts = np.bincount(idx)
    sums = np.bincount(idx, weights=delta)
    n = len(ids)
    out = {'hours': hours, 'nonempty_blocks': n, 'min_matches_per_block': int(counts.min()), 'max_matches_per_block': int(counts.max()), 'mean_improvement': float(delta.mean()), 'percentile_95': None, 'draws': draws}
    if n < 10:
        out['warning'] = 'Fewer than ten blocks; interval withheld.'
        return out
    rng = np.random.default_rng(seed)
    samples = rng.integers(n, size=(draws, n))
    means = sums[samples].sum(axis=1) / counts[samples].sum(axis=1)
    out['percentile_95'] = np.quantile(means, [.025, .975]).tolist()
    out['warning'] = 'Exploratory sensitivity only; selection and cross-block player dependence not accounted for.'
    return out


def reliability(y, p):
    y, p = np.asarray(y), np.asarray(p, float)
    per_match_loss(y, p)
    idx = np.minimum(np.floor(p * 20).astype(int), 19)
    rows = []
    for j in np.unique(idx):
        m = idx == j
        rows.append({'lower': float(j / 20), 'upper': float((j + 1) / 20), 'n': int(m.sum()), 'mean_prediction': float(p[m].mean()), 'observed_win_rate': float(y[m].mean())})
    return rows


def compare(y, a, b, timestamps, draws):
    delta = per_match_loss(y, b) - per_match_loss(y, a)
    day = np.asarray(timestamps, dtype=np.int64) // 86400000
    return {'mean_log_loss_improvement': float(delta.mean()), 'fraction_lower_individual_loss': float((delta > 0).mean()), 'block_sensitivity': [paired_block_bootstrap(delta, timestamps, h, draws) for h in (1, 3, 6)], 'utc_day_breakdown': [{'date': str(pd.to_datetime(int(d), unit='D', utc=True).date()), 'n': int((day == d).sum()), 'mean_improvement': float(delta[day == d].mean())} for d in np.unique(day)]}


def run(args):
    report_path = args.model_dir / 'model_report.json'
    r = json.loads(report_path.read_text())
    if r['experiment'] != 'V1_7_MATCH_OUTCOME_MODEL_SELECTION_NOT_SKILL' or r['implementation_version'] != '1.7.1' or r['test_metrics_computed'] or r['calibration_metrics_computed']:
        raise ValueError('Unexpected model report state')
    manifest_path = args.feature_dir / 'feature_report.json'
    if sha256(manifest_path) != r['source_feature_report_sha256']:
        raise ValueError('Feature manifest fingerprint mismatch')
    manifest = json.loads(manifest_path.read_text())
    name = 'match_labels_SEPARATE_LOCAL_ONLY.parquet'
    label_path = args.feature_dir / name
    expected = next(x for x in manifest['files'] if x['name'] == name)
    if label_path.stat().st_size != expected['size_bytes'] or sha256(label_path) != expected['sha256']:
        raise ValueError('Label file fingerprint mismatch')
    pred_path = args.model_dir / 'selection_predictions_LOCAL_ONLY.parquet'
    if r['prediction_file']['name'] != pred_path.name or sha256(pred_path) != r['prediction_file']['sha256']:
        raise ValueError('Prediction fingerprint mismatch')
    p = pd.read_parquet(pred_path, engine='pyarrow')
    if set(p.columns) != {'match_key', 'blue_win', *r['models']} or len(p) != r['selection_matches'] or p.match_key.isna().any() or p.match_key.duplicated().any():
        raise ValueError('Unexpected selection prediction schema or keys')
    lo = int(r['fixed_split_cutoffs']['train_cutoff_ms']); hi = int(r['calibration_cutoff_ms'])
    # Only timestamp/key metadata, never blue_win, from the original labels.
    times = pd.read_parquet(label_path, columns=['match_key', 'start_ms', 'end_ms'], filters=[('period', '==', 'validation'), ('start_ms', '>=', lo), ('start_ms', '<', hi), ('end_ms', '<', hi)], engine='pyarrow')
    if len(times) != len(p) or times.isna().any().any() or times.match_key.duplicated().any() or not (times.start_ms.ge(lo) & times.start_ms.lt(hi) & times.end_ms.lt(hi) & times.end_ms.gt(times.start_ms)).all():
        raise ValueError('Selection metadata mismatch')
    p = p.merge(times, on='match_key', how='outer', validate='one_to_one', indicator=True)
    if not p['_merge'].eq('both').all():
        raise ValueError('Selection keys mismatch')
    y = p.blue_win.to_numpy(); t = p.start_ms.to_numpy(dtype=np.int64)
    for model, v in r['models'].items():
        loss = per_match_loss(y, p[model]).mean()
        if not np.isclose(loss, v['selection']['log_loss'], rtol=0, atol=1e-10):
            raise ValueError('Reported log loss mismatch: ' + model)
    selected = r['selected_model']; cov = r['best_coverage_only_model']
    log = min((k for k in r['ranked_by_selection_log_loss'] if k.startswith('full_') and k.endswith('_logistic')), key=lambda k: r['models'][k]['selection']['log_loss'])
    win = min((k for k in r['ranked_by_selection_log_loss'] if k.startswith('win_rate_')), key=lambda k: r['models'][k]['selection']['log_loss'])
    pairs = [(selected, k) for k in dict.fromkeys(['neutral', 'train_prevalence', cov, win, log]) if k != selected]
    out = {'experiment': 'V1_8A_SELECTION_DIAGNOSTICS_NOT_FINAL_EVALUATION', 'source_model_report_sha256': sha256(report_path), 'selection_matches': len(p), 'selected_model': selected, 'comparisons': {a + '_vs_' + b: compare(y, p[a], p[b], t, args.draws) for a,b in pairs}, 'selection_reliability_bins': {k: reliability(y, p[k]) for k in dict.fromkeys([selected, log, cov, 'neutral'])}, 'api_calls': 0, 'postgres_writes': 0, 'models_fitted': 0, 'calibration_metrics_computed': False, 'test_metrics_computed': False, 'limitations': ['All estimates reuse model-selection data; not confirmatory.', 'Time-block resampling cannot eliminate dependence from recurring players or retrospective sampling; intervals are sensitivity diagnostics, not valid post-selection confidence intervals.', 'No cold-start stratification without player-level coverage metadata; team coverage differences do not identify absolute coverage.', 'No individual skill, causal influence, or Net Impact ablation assessed.']}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    dest = args.output_dir / 'diagnostics_report.json'; tmp = dest.with_suffix('.tmp.json')
    tmp.write_text(json.dumps(out, indent=2, allow_nan=False)+'\n'); tmp.replace(dest)
    print('Selection-only report:', dest)
    for k,v in out['comparisons'].items(): print(k, 'improvement:', round(v['mean_log_loss_improvement'], 8))
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--feature-dir',type=Path,default=DEFAULT_FEATURES); p.add_argument('--model-dir',type=Path,default=DEFAULT_MODELS); p.add_argument('--output-dir',type=Path,default=DEFAULT_OUT); p.add_argument('--draws',type=int,default=5000); a=p.parse_args()
    if not 100 <= a.draws <= 20000: p.error('--draws must be between 100 and 20000')
    run(a)

if __name__ == '__main__': main()
