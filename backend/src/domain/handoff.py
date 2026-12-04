"""Plan comparison-listening sessions with one setup per striker and bell style."""
from collections import defaultdict


def _rank(row):
    return (row["reason"] != "repeat_faint_capture", -(row["reference_distance"] or 0), row["id"])


def plan(records, capacity):
    ranked = sorted((row for row in records if row["review"]), key=_rank)
    sessions = defaultdict(list)
    known_bells = set()
    for row in ranked:
        if row["bell"] in known_bells:
            continue
        sessions[row["profile"], row["striker"]].append(row)
        known_bells.add(row["bell"])
    by_priority = sorted(sessions, key=lambda key: (_rank(sessions[key][0]), key))
    items = []
    for profile, striker in by_priority[:capacity]:
        checks = sessions[profile, striker][:2]
        items.append({"id": f"listen:{profile}:{striker}", "profile": profile, "striker": striker,
                      "reference_profile": profile,
                      "queue": [{"id": row["id"], "bell": row["bell"], "step": row["reason"]} for row in checks]})
    chosen = {row["bell"] for batch in items for row in batch["queue"]}
    return {"items": items, "capacity_unit": "one_striker_reference_listening_setup",
            "bells_in_session": len(chosen), "waiting_bells": sorted(known_bells - chosen),
            "unused_setup_slots": capacity - len(items)}
