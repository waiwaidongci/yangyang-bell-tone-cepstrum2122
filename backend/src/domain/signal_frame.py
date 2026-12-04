"""Extract gain-normalized real cepstral coefficients from a short strike frame."""
import numpy as np


FRAME_LENGTH = 32
SAMPLE_RATE = 3200
FIELDS = tuple(f"x{i:02d}" for i in range(1, FRAME_LENGTH + 1))
SIGNAL_FLOOR = 0.08


def transform(observations, terms):
    frame = np.array([observations[key] for key in FIELDS])
    centered = frame - frame.mean()
    rms = float(np.sqrt(np.mean(centered ** 2)))
    if rms < SIGNAL_FLOOR:
        return None, rms
    # Relative magnitude flooring avoids log(0) and retains scale invariance above the RMS floor.
    spectrum = np.abs(np.fft.rfft(centered / rms))
    limited = np.maximum(spectrum, 1e-4 * spectrum.max())
    cepstrum = np.fft.irfft(np.log(limited), n=FRAME_LENGTH)
    return cepstrum[1:terms + 1], rms
