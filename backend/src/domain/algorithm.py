"""Compare replica bell strikes with references, holding out distinct bells."""
from collections import defaultdict

import numpy as np

from src.domain.signal_frame import SIGNAL_FLOOR, SAMPLE_RATE, transform


def evaluate(rows, params):
    if {row["reading_kind"] for row in rows} - {"reference", "replica"}:
        raise ValueError("Strike records must be references or replicas.")
    references = defaultdict(list)
    features = {}
    for row in rows:
        mapped, rms = transform(row, params.cepstral_terms)
        features[row["id"]] = mapped, rms
        if row["reading_kind"] == "reference":
            if mapped is None:
                raise ValueError(f"Re-record faint reference strike {row['id']}.")
            references[row["profile"]].append(row)
    if len(references) < 3 or set(references) != {row["profile"] for row in rows}:
        raise ValueError("Provide at least three reference styles and a known style for every replica.")
    centers, held_out = {}, set()
    for profile, rows_for_profile in references.items():
        bells = sorted({row["bell"] for row in rows_for_profile})
        if len(bells) < 3:
            raise ValueError(f"Style {profile} requires strikes from three distinct reference bells.")
        holdout_bell = bells[-1]
        take = [features[row["id"]][0] for row in rows_for_profile if row["bell"] != holdout_bell]
        centers[profile] = np.mean(take, axis=0)
        held_out.update(row["id"] for row in rows_for_profile if row["bell"] == holdout_bell)
    correct, records = 0, []
    for row in rows:
        mapped, rms = features[row["id"]]
        gap, closest, coefficient, vector = None, None, None, ""
        if mapped is not None:
            gaps = {profile: float(np.linalg.norm(mapped - center)) for profile, center in centers.items()}
            closest = min(gaps, key=lambda profile: (gaps[profile], profile))
            gap = gaps[row["profile"]]
            coefficient = round(float(mapped[0]), 8)
            vector = ",".join(f"{coef:.6f}" for coef in mapped)
        if row["id"] in held_out:
            correct += closest == row["profile"]
        if mapped is None:
            reason = "repeat_faint_capture"
        elif closest != row["profile"] or gap > 0.34:
            reason = "compare_sustain_color"
        else:
            reason = "reference_match"
        records.append({
            "id": row["id"], "profile": row["profile"], "bell": row["bell"], "striker": row["striker"],
            "cepstrum_c1": coefficient, "cepstral_vector": vector, "closest_profile": closest,
            "reference_distance": round(gap, 8) if gap is not None else None, "rms": round(rms, 8),
            "reason": reason, "review": bool(row["reading_kind"] == "replica" and reason != "reference_match"),
        })
    return {
        "metrics": {"reference_holdout_accuracy": round(correct / len(held_out), 8)},
        "diagnostics": {"holdout_strikes": len(held_out), "sample_rate_hz": SAMPLE_RATE,
                        "cepstral_terms": params.cepstral_terms, "minimum_rms": SIGNAL_FLOOR,
                        "style_centers": {key: value.round(8).tolist() for key, value in centers.items()}},
        "records": records,
    }
