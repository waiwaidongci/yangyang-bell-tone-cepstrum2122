"""Input contract for 青铜展陈铃复制件录音复听."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-bell-tone-cepstrum'
TITLE = '青铜展陈铃复制件录音复听'
METHOD = '实倒谱短窗特征'
TEAM = '迁州民艺馆复制件工坊的三位清样员和一位录音技师'
WORKFLOW = '展陈用青铜铃复制件出库前按锤头录一段衰减。原流程只看谱峰截图，增益变化会影响人工读数，同批试敲重复安排，音色漂移与录音过弱也需分流。'
DOWNSTREAM = '交接释放后的倒谱向量、各款参考铃的距离与按同款锤头校准组批处理的听音清单。'
RESOURCE = 'bronze-replica-chime-windows'
SAMPLE_FILE = 'qianzhou-bronze-chime-c11.json'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    profile: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    bell: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    striker: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    reading_kind: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    x01: float = Field(ge=-3, le=3)
    x02: float = Field(ge=-3, le=3)
    x03: float = Field(ge=-3, le=3)
    x04: float = Field(ge=-3, le=3)
    x05: float = Field(ge=-3, le=3)
    x06: float = Field(ge=-3, le=3)
    x07: float = Field(ge=-3, le=3)
    x08: float = Field(ge=-3, le=3)
    x09: float = Field(ge=-3, le=3)
    x10: float = Field(ge=-3, le=3)
    x11: float = Field(ge=-3, le=3)
    x12: float = Field(ge=-3, le=3)
    x13: float = Field(ge=-3, le=3)
    x14: float = Field(ge=-3, le=3)
    x15: float = Field(ge=-3, le=3)
    x16: float = Field(ge=-3, le=3)
    x17: float = Field(ge=-3, le=3)
    x18: float = Field(ge=-3, le=3)
    x19: float = Field(ge=-3, le=3)
    x20: float = Field(ge=-3, le=3)
    x21: float = Field(ge=-3, le=3)
    x22: float = Field(ge=-3, le=3)
    x23: float = Field(ge=-3, le=3)
    x24: float = Field(ge=-3, le=3)
    x25: float = Field(ge=-3, le=3)
    x26: float = Field(ge=-3, le=3)
    x27: float = Field(ge=-3, le=3)
    x28: float = Field(ge=-3, le=3)
    x29: float = Field(ge=-3, le=3)
    x30: float = Field(ge=-3, le=3)
    x31: float = Field(ge=-3, le=3)
    x32: float = Field(ge=-3, le=3)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    cepstral_terms: int = Field(6, ge=3, le=10)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows


RULE = {"metric": 'reference_holdout_accuracy', "operator": '>=', "threshold": 0.85,
        "success_action": 'release_bronze_listening_sessions', "fallback_action": 'remeasure_bell_reference_profiles'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
