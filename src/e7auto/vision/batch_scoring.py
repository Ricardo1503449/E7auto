"""Batch color and structure checks before the ordered, full-precision verification."""
from __future__ import annotations

from itertools import batched

import numpy as np


# Limit temporary storage even for unusually large client sizes.
_MAX_PHASE_PIXELS = 196_608
_MAX_SAMPLE_PIXELS = 32_768
# Floating-point accumulation differs between matrix products and the final
# scalar reductions. Widen only the rejection bounds, never the acceptance gates.
_ROUNDING_MARGIN = 1e-9


class BatchScoreData:
    """Read-only template statistics for phases sharing one pixel grid."""

    def __init__(self, candidates, coverage):
        # All phases use the same flattened pixel order, including zero weights
        # where a pixel only belongs to another phase. The split only affects work.
        indices = np.flatnonzero(coverage)
        indices = indices[np.argsort(-coverage[indices])]
        self.ys, self.xs = np.divmod(indices, candidates[0].size[0])
        self.weights = np.stack([candidate.mask.ravel()[indices] for candidate in candidates]).astype(np.float64)
        self.squared = self.weights ** 2
        self.weight_sum = self.weights.sum(axis=1)
        self.squared_sum = self.squared.sum(axis=1)
        pixels = np.stack([candidate.image[self.ys, self.xs] for candidate in candidates]).astype(np.float64)
        self.mean = np.einsum("pn,pnc->pc", self.weights, pixels) / self.weight_sum[:, None]
        centered = pixels - self.mean[:, None, :]
        self.variance = np.einsum("pn,pnc,pnc->p", self.squared, centered, centered)
        del centered
        self.energy = np.einsum("pn,pnc,pnc->p", self.squared, pixels, pixels)
        self.weighted = pixels * self.squared[:, :, None]
        self.weighted_sum = self.weighted.sum(axis=1)
        self.split = len(indices) * 2 // 3
        self.first_energy = np.einsum("pnc,pnc->p", self.weighted[:, :self.split], pixels[:, :self.split])
        for value in vars(self).values():
            if isinstance(value, np.ndarray):
                value.setflags(write=False)

    def _color_terms(self, values, part):
        """One row per placement, one column per phase."""
        energy = np.einsum("bnc,bnc->bn", values, values) @ self.squared[:, part].T
        weighted = self.weighted[:, part].reshape(len(self.weights), -1)
        cross = values.reshape(len(values), -1) @ weighted.T
        return energy, cross

    def _structure_possible(self, values, energy, cross, tolerance, structure):
        # Same coverage-weighted means and squared-mask covariance as _small_scores.
        rows = len(values)
        channels = values.transpose(0, 2, 1).reshape(rows * 3, -1)
        mean = (channels @ self.weights.T).reshape(rows, 3, -1) / self.weight_sum
        weighted_sum = (channels @ self.squared.T).reshape(rows, 3, -1)
        variance = energy - (mean * (2 * weighted_sum - mean * self.squared_sum)).sum(axis=1)
        numerator = cross - (mean * self.weighted_sum.T).sum(axis=1)
        numerator -= ((weighted_sum - mean * self.squared_sum) * self.mean.T).sum(axis=1)
        lower = np.maximum(0, variance - tolerance) * np.maximum(0, self.variance - tolerance)
        return numerator + tolerance >= structure * np.sqrt(lower)

    def possible(self, source, locations, threshold, structure):
        """Conservatively screen placements. Only the original scorer can authorize a hit."""
        width = source.shape[1]
        offsets = self.ys * width + self.xs
        batch_size = max(1, _MAX_SAMPLE_PIXELS // len(offsets))
        flat = source.reshape(-1, 3)

        def sample(starts, part):
            indices = starts[:, None] + offsets[part]
            return np.take(flat, indices, axis=0).astype(np.float64)

        # For masked vectors I, T, a passing color requires 2 I·T >= a (|I|² + |T|²)
        # by AM-GM, a=(1+threshold)/2. Thus even a partial |a I - T|² cannot
        # exceed (1-a²)|T|². Leave roundoff and near-zero variances to the exact check.
        a = (1 + threshold) / 2
        first, rest = slice(None, self.split), slice(self.split, None)
        for chunk in batched(locations, batch_size):
            starts = np.asarray(chunk)
            left = sample(starts, first)
            energy, cross = self._color_terms(left, first)
            error = a * a * energy - 2 * a * cross + self.first_energy
            possible = error <= (1 - a * a) * self.energy + _ROUNDING_MARGIN * (self.energy + energy)
            keep = np.any(possible, axis=1)
            if not np.any(keep):
                continue
            if not np.all(keep):
                starts, left = starts[keep], left[keep]
                energy, cross, possible = energy[keep], cross[keep], possible[keep]
            right = sample(starts, rest)
            more_energy, more_cross = self._color_terms(right, rest)
            energy += more_energy
            cross += more_cross
            tolerance = _ROUNDING_MARGIN * (self.energy + energy)
            error = self.energy + energy - 2 * cross
            possible &= error <= (1 - threshold) * np.sqrt(self.energy * energy) + tolerance
            if not np.any(possible):
                continue
            values = np.concatenate((left, right), axis=1)
            possible &= self._structure_possible(values, energy, cross, tolerance, structure)
            for row, phase in zip(*np.nonzero(possible)):
                yield int(phase), int(starts[row])


def filter_windows(cache, source, windows, size, threshold, structure):
    """Batch adjacent phases, retaining the original order of phases and search windows."""
    width, height = size
    # Leave room for template generation and the original verification cache.
    pixel_budget = min(_MAX_PHASE_PIXELS, cache.max_bytes // 320)
    phase_count = pixel_budget // (width * height)
    if phase_count < 2:
        yield from windows
        return
    stride = source.shape[1]
    for group in batched(windows, phase_count):
        candidates = [candidate for candidate, _ in group]
        if any(candidate.mask is None or candidate.mask.dtype != np.float32
               or candidate.size != size or not candidate.structured for candidate in candidates):
            yield from group
            continue
        locations = set()
        by_window = []
        for _, regions in group:
            starts = []
            for x, y, area in regions:
                points = [
                    (y + dy) * stride + x + dx
                    for dy in range(area.shape[0] - height + 1)
                    for dx in range(area.shape[1] - width + 1)
                ]
                starts.append(points)
                locations.update(points)
            by_window.append(starts)
        if not locations:
            continue
        data = cache.batch_score_data(candidates)
        allowed = set(data.possible(source, locations, threshold, structure))
        for phase, (candidate, regions) in enumerate(group):
            accepted = [region for region, points in zip(regions, by_window[phase])
                        if any((phase, point) in allowed for point in points)]
            if accepted:
                yield candidate, accepted
        del data
