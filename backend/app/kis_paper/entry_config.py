"""관찰 후 진입(OBSERVE_THEN_ENTER) 진입 모드 설정 — 런타임 오버라이드 SSOT.

값은 `runtime_overrides.json` 의 ``entry_settings`` 객체에 저장된다(runtime_config 와
같은 파일·같은 락). `.env` 에는 이 키들이 없다 — 같은 값이 두 곳에 있어 한쪽만 바뀌는
문제를 원천 차단한다. 유효 진입 시작 시각은 ``max(window_start, entry_open_time)``.

모든 규칙은 *신규 BUY 후보를 줄이는 방향*으로만 작동한다(주문 경로 앞단 필터).
broker / OrderExecutor / route_order import 0건. 안전 플래그 미접촉.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any

ENTRY_MODES = ("observe_then_enter", "legacy")
PRODUCTION_DEFAULT_ENTRY_MODE = "observe_then_enter"
# 프로세스 기본값. (테스트 conftest 가 *기존* 테스트를 legacy 로 고정할 때만 바꾼다.)
DEFAULT_ENTRY_MODE = PRODUCTION_DEFAULT_ENTRY_MODE

ENTRY_OPEN_TIMES = ("09:30", "09:50", "10:00")
GATE_MODES_3 = ("gate", "score", "off")
GATE_MODES_2 = ("gate", "off")


@dataclass(frozen=True)
class EntryConfig:
    entry_mode: str = PRODUCTION_DEFAULT_ENTRY_MODE
    # G0 관찰 구간
    entry_open_time: str = "09:50"
    # G1 거래 활발도 (순위 컷 없음 — 최소 기준만)
    entry_value_mode: str = "gate"
    entry_min_trading_value_krw: int = 1_000_000_000
    entry_min_value_pace: float = 1.0
    entry_rank_max_age_sec: int = 600
    # G2 수급 (기본 score)
    entry_flow_mode: str = "score"
    entry_flow_min_ratio: float = 0.02
    entry_flow_require_data: bool = False
    # G3 갭상승 관찰
    entry_gap_mode: str = "gate"
    entry_gap_threshold: float = 0.02
    entry_gap_observe_min: int = 60
    entry_gap_max_fill: float = 0.5
    # G4 추격 금지
    entry_chase_mode: str = "gate"
    entry_max_vwap_extension: float = 0.03
    entry_max_day_change: float = 0.15
    # G5 테마 (기본 score)
    entry_theme_mode: str = "score"
    entry_theme_top_k: int = 3
    # G6 레버리지·인버스 제외
    entry_leveraged_mode: str = "gate"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def observe(self) -> bool:
        return self.entry_mode == "observe_then_enter"


# key → (kind, allowed/range, 한국어 라벨)
_SPEC: dict[str, tuple[str, Any, str]] = {
    "entry_mode": ("enum", ENTRY_MODES, "진입 모드"),
    "entry_open_time": ("enum", ENTRY_OPEN_TIMES, "진입 시작 시각"),
    "entry_value_mode": ("enum", GATE_MODES_3, "거래 활발도 조건"),
    "entry_min_trading_value_krw": ("int", (0, 100_000_000_000), "최소 거래대금"),
    "entry_min_value_pace": ("float", (0.0, 10.0), "거래대금 속도 기준"),
    "entry_rank_max_age_sec": ("int", (30, 3600), "시세 최대 나이(초)"),
    "entry_flow_mode": ("enum", GATE_MODES_3, "수급 조건"),
    "entry_flow_min_ratio": ("float", (0.0, 0.5), "수급 최소 비율"),
    "entry_flow_require_data": ("bool", None, "수급 데이터 필수"),
    "entry_gap_mode": ("enum", GATE_MODES_2, "갭상승 관찰 조건"),
    "entry_gap_threshold": ("float", (0.005, 0.3), "갭 기준"),
    "entry_gap_observe_min": ("int", (0, 240), "갭 관찰 시간(분)"),
    "entry_gap_max_fill": ("float", (0.0, 1.0), "갭 메움 허용 비율"),
    "entry_chase_mode": ("enum", GATE_MODES_2, "추격 금지 조건"),
    "entry_max_vwap_extension": ("float", (0.005, 0.3), "VWAP 대비 최대 이격"),
    "entry_max_day_change": ("float", (0.01, 0.3), "전일 대비 최대 상승률"),
    "entry_theme_mode": ("enum", GATE_MODES_3, "테마 조건"),
    "entry_theme_top_k": ("int", (1, 20), "주도 테마 수"),
    "entry_leveraged_mode": ("enum", GATE_MODES_2, "레버리지 제외 조건"),
}

ENTRY_KEYS = tuple(_SPEC)


class EntryConfigValidationError(ValueError):
    """한국어 메시지 carry — API 가 400 으로 변환."""


def _coerce(key: str, value: Any) -> Any:
    kind, rng, label = _SPEC[key]
    if kind == "enum":
        v = str(value or "").strip().lower()
        if v not in rng:
            raise EntryConfigValidationError(f"{label}은(는) {', '.join(rng)} 중 하나여야 해요.")
        return v
    if kind == "bool":
        if isinstance(value, bool):
            return value
        raise EntryConfigValidationError(f"{label}은(는) true/false 여야 해요.")
    if isinstance(value, bool):
        raise EntryConfigValidationError(f"{label}은(는) 숫자여야 해요.")
    try:
        v = int(value) if kind == "int" else float(value)
    except (TypeError, ValueError):
        raise EntryConfigValidationError(f"{label}은(는) 숫자여야 해요.") from None
    lo, hi = rng
    if not (lo <= v <= hi):
        raise EntryConfigValidationError(f"{label}은(는) {lo}~{hi} 사이여야 해요.")
    return v


def validate_entry_settings(partial: dict[str, Any]) -> dict[str, Any]:
    """부분 입력 검증 → 정규화 dict. 모르는 키는 거부(화이트리스트)."""
    if not isinstance(partial, dict):
        raise EntryConfigValidationError("진입 설정은 객체여야 해요.")
    unknown = sorted(set(partial) - set(_SPEC))
    if unknown:
        raise EntryConfigValidationError(f"알 수 없는 진입 설정: {', '.join(unknown)}")
    return {k: _coerce(k, v) for k, v in partial.items() if v is not None}


def sanitize_persisted(raw: Any) -> dict[str, Any]:
    """저장 파일에서 읽은 값 — 유효한 키만 남긴다(손상값은 조용히 기본값 폴백)."""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k not in _SPEC or v is None:
            continue
        try:
            out[k] = _coerce(k, v)
        except EntryConfigValidationError:
            continue
    return out


def effective_entry_config() -> EntryConfig:
    from app.core.runtime_config import _load_entry_settings

    stored = sanitize_persisted(_load_entry_settings())
    base = {"entry_mode": DEFAULT_ENTRY_MODE}
    base.update(stored)
    names = {f.name for f in fields(EntryConfig)}
    return EntryConfig(**{k: v for k, v in base.items() if k in names})


def effective_entry_mode() -> str:
    return effective_entry_config().entry_mode


def entry_config_payload() -> dict[str, Any]:
    """GET /api/runtime-config/entry 응답 — 실효값 + 선택지 + 기본값."""
    cfg = effective_entry_config()
    return {
        "values": cfg.to_dict(),
        "defaults": EntryConfig().to_dict(),
        "options": {
            k: list(rng) for k, (kind, rng, _l) in _SPEC.items() if kind == "enum"
        },
        "ranges": {
            k: list(rng) for k, (kind, rng, _l) in _SPEC.items() if kind in ("int", "float")
        },
        "labels": {k: lbl for k, (_kind, _rng, lbl) in _SPEC.items()},
        "notes": {
            "entry_flow_mode": "엄격(gate) 모드는 수급이 확인된 종목만 사므로 거래 수가 크게 줄 수 있어요.",
            "entry_open_time": "자동매매 시작 시각(KIS_PAPER_AUTO_ORDER_WINDOW_START)보다 이르게는 진입하지 않아요.",
        },
        "is_live_authorization": False,
    }


__all__ = [
    "ENTRY_MODES", "ENTRY_KEYS", "ENTRY_OPEN_TIMES",
    "PRODUCTION_DEFAULT_ENTRY_MODE", "DEFAULT_ENTRY_MODE",
    "EntryConfig", "EntryConfigValidationError",
    "validate_entry_settings", "sanitize_persisted",
    "effective_entry_config", "effective_entry_mode", "entry_config_payload",
]
