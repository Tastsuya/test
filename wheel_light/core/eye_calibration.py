"""Estimate shared EAR thresholds from labelled, frontal eye measurements."""
import math


def estimate_ear_thresholds(open_samples, closed_samples, min_samples=12):
    """Use the gap between open P10 and closed P90 for both eyes.

    Each sample is (left EAR, right EAR). The 0.02 minimum gap is a
    conservative calibration heuristic, not a guarantee of detection accuracy.
    Reject overlapping measurements instead of inventing a usable threshold.
    """
    def valid(samples):
        return [(left, right) for left, right in samples
                if all(value is not None and math.isfinite(value) and 0 < value <= .6
                       for value in (left, right))]

    opened, closed = valid(open_samples), valid(closed_samples)
    if min(len(opened), len(closed)) < min_samples:
        raise ValueError("有効な測定が不足しています（開眼%d / 閉眼%d、各%d以上必要）。"
                         % (len(opened), len(closed), min_samples))

    def percentile(values, fraction):
        values = sorted(values)
        position = (len(values) - 1) * fraction
        low = int(position)
        high = min(low + 1, len(values) - 1)
        return values[low] + (values[high] - values[low]) * (position - low)

    open_low = min(percentile([sample[eye] for sample in opened], .1) for eye in (0, 1))
    closed_high = max(percentile([sample[eye] for sample in closed], .9) for eye in (0, 1))
    gap = open_low - closed_high
    if gap < .02:
        raise ValueError("開眼と閉眼のEARを十分に区別できません（開眼下限%.3f / 閉眼上限%.3f）。"
                         "照明・顔の大きさ・カメラ位置を確認し、自然に閉眼して再測定してください。"
                         % (open_low, closed_high))
    return closed_high + gap / 3, open_low - gap / 3
