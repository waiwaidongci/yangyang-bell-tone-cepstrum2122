"""Simulate documented room-recording strikes for three decorative replica bell profiles."""
from random import Random

import numpy as np


def _samples(profile, rng, faint):
    modes = ((3.1, 7.4, 11.8), (4.8, 9.1, 13.9), (6.4, 10.8, 14.5))[profile]
    time = np.arange(32)
    phase = rng.uniform(-0.17, 0.17)
    crest = np.exp(-time / 18) * sum(
        weight * np.sin(2 * np.pi * (mode + rng.uniform(-0.07, 0.07)) * time / 32 + phase)
        for mode, weight in zip(modes, (1.25, .57, .31))
    )
    gain = 0.03 if faint else rng.uniform(.68, 1.13)
    return [round(float(signal) * gain + rng.uniform(-0.009, .009), 6) for signal in crest]


def sample_rows():
    rng = Random(73792)
    rows = []
    for index in range(180):
        profile, position = divmod(index, 60)
        reference = position < 18
        wrong_profile = not reference and position % 7 in (1, 2)
        faint = not reference and position % 11 == 4
        frame = _samples((profile + int(wrong_profile)) % 3, rng, faint)
        rows.append({
            "id": f"strike-{index + 1:03d}", "profile": ("short", "rounded", "open")[profile],
            "bell": f"ref-{profile}-{position // 6}" if reference else f"rep-{profile}-{(position - 18) // 3}",
            "striker": ("felt_small", "softwood_flat")[position % 2],
            "reading_kind": "reference" if reference else "replica",
            **{f"x{i:02d}": amplitude for i, amplitude in enumerate(frame, 1)},
        })
    return rows
