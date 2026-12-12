"""Rolling, same-horizon evaluation for one model's daily lock counts."""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean, median


# Evidence requirements are part of the estimator, not business inputs.
_MIN_TRAIN = 12
_HOLDOUT = 24
_MIN_PER_CLASS = 5
_MIN_PER_BIN = 5
_BASELINES = ("recent_7", "recent_28", "weekday")


def _window(daily, end, days):
    values = [daily.get(end - timedelta(days=i)) for i in range(days)]
    if any(value is None or value < 0 for value in values):
        return None
    return values


@dataclass(frozen=True)
class _Month:
    origin: date
    prefix: int
    tail: int

    @property
    def total(self):
        return self.prefix + self.tail


def _months(daily, cutoff, remaining):
    """Only complete, strictly earlier months with a nonempty prefix."""
    first = cutoff.replace(day=1)
    for start in sorted({day.replace(day=1) for day in daily if day < first}):
        length = monthrange(start.year, start.month)[1]
        if length <= remaining:
            continue
        end = start.replace(day=length)
        counts = _window(daily, end, length)
        if counts is not None:
            yield _Month(end - timedelta(days=remaining), sum(counts[remaining:]), sum(counts[:remaining]))


def _forecast(daily, origin, remaining, past):
    week = _window(daily, origin, 7)
    four_weeks = _window(daily, origin, 28)
    weekday = None
    if four_weeks is not None:
        # Offsets 6, 13, 20, 27 match tomorrow's weekday in this reversed window.
        weekly_pattern = [sum(four_weeks[offset::7]) / 4 for offset in range(6, -1, -1)]
        weekday = sum(weekly_pattern[i % 7] for i in range(remaining))

    prefix = _window(daily, origin, origin.day)
    cumulative = sum(prefix) if prefix is not None else None
    distribution = []
    if cumulative and remaining:
        # Transfer only the change in daily pace, accounting for different month
        # lengths. A real zero prefix has no defined relative pace.
        distribution = [
            (cumulative * month.origin.day * month.tail) / (origin.day * month.prefix)
            for month in past if month.prefix
        ]
    return cumulative, {
        "recent_7": sum(week) * remaining / 7 if week is not None else None,
        "recent_28": sum(four_weeks) * remaining / 28 if four_weeks is not None else None,
        "weekday": weekday,
        "month_progress": median(distribution) if distribution else None,
    }, distribution


def _probability(distribution, required):
    # Laplace smoothing avoids certainty with a finite empirical distribution.
    hits = sum(value >= required for value in distribution)
    return (hits + 1) / (len(distribution) + 2)


def _method_stats(estimate, errors, checks):
    archived = errors["archive"]
    replay = errors["replay"]
    return {
        "remaining": round(estimate) if estimate is not None else None,
        "samples": len(archived) + len(replay),
        "mae": round(mean(archived + replay), 2) if archived or replay else None,
        "archived_samples": len(archived),
        "archived_mae": round(mean(archived), 2) if archived else None,
        "replay_samples": len(replay),
        "replay_mae": round(mean(replay), 2) if replay else None,
        "plan_checks": {
            kind: {"samples": len(matches), "correct": sum(matches)}
            for kind, matches in checks.items()
        },
    }


def _check_holdout(folds, probability):
    """Score the pre-specified progress estimator out of time, never tune on these labels."""
    folds = folds[-_HOLDOUT:]
    scores = {
        "samples": len(folds), "mae": None, "baseline_mae": None,
        "brier": None, "baseline_brier": None, "calibration_error": None,
    }
    if len(folds) < _HOLDOUT:
        return scores, f"可核验的留出月份不足 {_HOLDOUT} 个"
    positives = sum(hit for _, hit, _ in folds)
    rate = positives / len(folds)
    # The best constant on held-out labels is a scoring benchmark only.
    brier = mean((p - hit) ** 2 for p, hit, _ in folds)
    constant_brier = rate * (1 - rate)
    mae = mean(errors["month_progress"] for _, _, errors in folds)
    baseline = min(mean(errors[method] for _, _, errors in folds) for method in _BASELINES)
    bins = defaultdict(list)
    for p, hit, _ in folds:
        bins[int(3 * p)].append(p - hit)
    calibration = sum(abs(sum(errors)) for errors in bins.values()) / len(folds)
    scores.update(
        mae=round(mae, 2), baseline_mae=round(baseline, 2), brier=round(brier, 4),
        baseline_brier=round(constant_brier, 4), calibration_error=round(calibration, 4),
    )
    if min(positives, len(folds) - positives) < _MIN_PER_CLASS:
        return scores, "留出月中达标或未达标的样本不足"
    if mae > baseline or brier >= constant_brier:
        return scores, "留出月的锁单误差或概率评分未通过基准验证"
    if sum(len(group) >= _MIN_PER_BIN for group in bins.values()) < 2:
        return scores, "可校准的概率分组不足"
    local = bins[int(3 * probability)] if probability is not None else []
    if len(local) < _MIN_PER_BIN:
        return scores, "当前概率区间的留出样本不足"
    if calibration > 0.10 or abs(mean(local)) > 0.15:
        return scores, "留出月概率校准误差过大"
    return scores, ""


def evaluate_history(daily, cutoff, plan, *, archived_plans=None, archived_daily=None):
    """Evaluate one model through an inclusive complete calendar date.

    Keys are dates. Each archive is keyed by the historical forecast origin,
    and must contain only the plan or daily series available at that point.
    Final counts can score forecasts. Date-truncated reconstructions without
    vintage evidence can never supply the probability calibration sample.
    """
    archived_plans = archived_plans or {}
    archived_daily = archived_daily or {}
    remaining = monthrange(cutoff.year, cutoff.month)[1] - cutoff.day
    history = list(_months(daily, cutoff, remaining)) if remaining else []
    actual, forecasts, distribution = _forecast(daily, cutoff, remaining, history)
    errors = {key: {"archive": [], "replay": []} for key in forecasts}
    checks = {key: {"archive": [], "replay": []} for key in forecasts}
    folds = []
    archive_count = replay_count = plan_count = archived_plan_count = 0
    for index, month in enumerate(history):
        origin = month.origin
        snapshot = archived_daily.get(origin)
        if snapshot is None:
            kind = "replay"
            prefix, predictions, samples = _forecast(daily, origin, remaining, history[:index])
            replay_count += 1
        else:
            kind = "archive"
            # Recompute training pairs from the vintage, including any revisions
            # that were known then. Never backfill its gaps from final counts.
            prefix, predictions, samples = _forecast(snapshot, origin, remaining, _months(snapshot, origin, remaining))
            if prefix is None:
                continue
            archive_count += 1
        losses = {}
        for key, prediction in predictions.items():
            if prediction is not None:
                losses[key] = abs(prefix + prediction - month.total)
                errors[key][kind].append(losses[key])
        threshold = archived_plans.get(origin)
        if threshold is None or threshold <= 0:
            continue
        plan_count += 1
        met = month.total >= threshold
        for key in losses:
            checks[key][kind].append((prefix + predictions[key] >= threshold) == met)
        if kind == "archive":
            archived_plan_count += 1
            # Already achieved thresholds would inflate validation performance.
            if threshold > prefix and len(samples) >= _MIN_TRAIN and all(key in losses for key in _BASELINES):
                folds.append((_probability(samples, threshold - prefix), met, losses))

    probability = None
    if not remaining:
        reason = "本月已结束，按最终差额核对"
    elif actual is None:
        reason = "本月日锁单数据不完整"
    elif plan is None or plan < 0:
        reason = "缺少有效的本月计划"
    elif plan == 0:
        reason = "本月计划为零"
    elif actual >= plan:
        reason = "累计锁单已达计划"
    elif actual == 0:
        reason = "累计锁单为零，无法估计月内节奏变化"
    elif len(distribution) < _MIN_TRAIN:
        reason = f"可比月内进度样本不足 {_MIN_TRAIN} 个"
    elif not archive_count:
        reason = "缺少当时的日锁单留档，仅可事后回放"
    elif not archived_plan_count:
        reason = "缺少当时的有效计划版本，仅验证锁单量"
    else:
        probability = _probability(distribution, plan - actual)
        reason = ""
    holdout, gate = _check_holdout(folds, probability)
    reason = reason or gate
    tails = [month.tail for month in history]
    basis = "replay" if replay_count else "none"
    if archive_count:
        basis = "mixed" if replay_count else "archive"
    return {
        "samples": len(history), "archived_samples": archive_count, "plan_samples": plan_count,
        "remaining_range": [min(tails), max(tails)] if tails else None,
        "methods": {key: _method_stats(value, errors[key], checks[key]) for key, value in forecasts.items()},
        "basis": basis, "holdout": holdout, "probability_samples": holdout["samples"],
        "probability": None if reason else round(probability, 4), "reason": reason,
    }
