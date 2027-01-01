"""Controller-video curve display with estimated interpolation and offset previews."""
from datetime import datetime
from functools import lru_cache
from math import isfinite
from statistics import median

from .heating_curve_data import OFFSET_GAIN, READOUT_OUTDOORS, REFERENCE_OFFSETS, TARGETS

FACTOR_KNOTS = [(-40, 5.54), (-30, 4.82), (-20, 4.04), (-10, 3.20),
                (0, 2.50), (10, 1.52), (20, .38), (25, -.50), (30, -1.20)]
RECORDED_LIMITS = {1: (20, 55), 2: (20, 45)}
import os
ACTIVE_LIMITS = {i: (lo, int(os.getenv(f'CURVE_{i}_PREVIEW_MAX', hi)))
                 for i,(lo,hi) in RECORDED_LIMITS.items()}
if any(not lo < hi <= 80 for lo,hi in ACTIVE_LIMITS.values()):
    raise ValueError('Curve preview ceilings must be between 21 and 80')


def _factor(outside):
    a, b = FACTOR_KNOTS[0], FACTOR_KNOTS[-1]
    for left, right in zip(FACTOR_KNOTS, FACTOR_KNOTS[1:]):
        if left[0] <= outside <= right[0]:
            a, b = left, right
            break
    fraction = min(1, max(0, (outside-a[0])/(b[0]-a[0])))
    return a[1] + fraction*(b[1]-a[1])


@lru_cache(maxsize=30)
def _profile(circuit, slope):
    """Extend clipped ends for offset previews, preserving the recorded curve."""
    values = TARGETS[circuit][slope]
    low, high = RECORDED_LIMITS[circuit]
    warm_edge = max((i for i, value in enumerate(values) if value == low), default=0)
    cold_edge = next((i for i, value in enumerate(values) if value == high), len(values)-1)
    profile = list(values)
    for i, value in enumerate(values):
        if value == low and i < warm_edge:
            profile[i] = round(low + slope*(_factor(30-i)-_factor(30-warm_edge)), 2)
        elif value == high and i > cold_edge:
            profile[i] = round(high + slope*(_factor(30-i)-_factor(30-cold_edge)), 2)
    return tuple(profile)


def predict(outside, slope, offset, circuit, correction=0):
    if slope == 0 or not 0 < slope <= 15:
        return None  # Curve0 is a user-defined table.
    low, high = ACTIVE_LIMITS[circuit]
    if slope in TARGETS[circuit]:
        profile = _profile(circuit, slope)
        position = min(70, max(0, 30-outside))
        left = int(position)
        right = min(70, left+1)
        base = profile[left] + (position-left)*(profile[right]-profile[left])
        target = base + OFFSET_GAIN*(offset-REFERENCE_OFFSETS[circuit])
    else:
        target = 19.5 + slope*_factor(outside) + OFFSET_GAIN*offset
    return min(high, max(low, target+correction))


def calibration(samples, slope, offset, circuit):
    """Conservative display-only correction from distinct coherent operating samples.

    Do not learn from stale/asynchronous cloud pairs, limit plateaus, room/point
    overrides, or a narrow temperature cluster. Never adjust physical settings.
    """
    bins = {}
    for p in samples:
        if p.get('slope') != slope or p.get('offset') != offset or not p.get('calibration_safe'):
            continue
        try:
            outside, target = p['curve_outside'], p['target']
            if not all(isinstance(v, (float, int)) and isfinite(v) for v in (outside, target)):
                continue
            times = [datetime.fromisoformat(p[k]) for k in ('curve_outside_at', 'target_at')]
            if (max(times)-min(times)).total_seconds() > 120:
                continue
            if min(times) < datetime.fromisoformat(p['settings_at']):
                continue  # Do not train on a target from before these settings.
            prediction = predict(outside, slope, offset, circuit)
            low, high = ACTIVE_LIMITS[circuit]
            if prediction is None or not low+1 < prediction < high-1 or not low+1 < target < high-1:
                continue
            residual = target-prediction
            if abs(residual) > 3:
                continue
            bins[round(outside)] = (outside, residual)
        except (ValueError, TypeError, KeyError):
            continue
    eligible = list(bins.values())
    span = max((p[0] for p in eligible), default=0)-min((p[0] for p in eligible), default=0)
    correction = 0
    if len(eligible) >= 3 and span >= 3:
        residuals = [p[1] for p in eligible]
        center = median(residuals)
        if median(abs(v-center) for v in residuals) <= .75:
            correction = round(max(-2, min(2, center)), 2)
    return {'correction': correction, 'matched_bins': len(eligible), 'outdoor_span': round(span, 1)}


def model(circuit, slope, offset, samples):
    if type(slope) not in (int, float) or type(offset) not in (int, float):
        return None
    if slope == 0:
        return {'available': False, 'reason': 'Custom curve selected; preset estimate unavailable.'}
    if not 0 < slope <= 15 or not isfinite(offset):
        return {'available': False, 'reason': 'Curve settings unavailable.'}
    if slope in TARGETS[circuit]:
        # Keep the video readouts intact rather than nudging them to asynchronous cloud data.
        adjustment = {'correction': 0, 'matched_bins': 0, 'outdoor_span': 0}
    else:
        adjustment = calibration(samples, slope, offset, circuit)
    return {'available': True, 'source': 'Controller curve and offset videos', 'estimated': True,
            'factor_knots': FACTOR_KNOTS, 'base': 19.5, 'offset_gain': OFFSET_GAIN,
            'minimum': ACTIVE_LIMITS[circuit][0], 'maximum': ACTIVE_LIMITS[circuit][1],
            'recorded_maximum': RECORDED_LIMITS[circuit][1],
            'limits_source': 'Estimated profile with preview limits',
            'reference_offset': REFERENCE_OFFSETS[circuit],
            'profiles': {preset: _profile(circuit, preset) for preset in TARGETS[circuit]},
            'readout_outdoors': READOUT_OUTDOORS[circuit],
            'slope_extrapolated': not 1 <= slope <= 10, **adjustment,
            'points': [{'outside': t, 'target': round(predict(t, slope, offset, circuit, adjustment['correction']), 2)}
                       for t in range(30, -41, -1)]}
