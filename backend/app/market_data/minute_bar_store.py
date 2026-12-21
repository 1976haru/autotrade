"""끝난 날의 N분봉 디스크 저장소 — 같은 과거 자료를 매일 다시 받지 않기 위한 캐시.

실측(2026-12-21 장중): 분봉 호출 4,247건 중 3,037건이 *이미 끝난 날* 의 재조회였다.
끝난 날의 봉은 변하지 않으므로 종목별 JSON 으로 저장하고 다음 날은 새 하루만 받는다.

- 기본은 꺼짐. 앱 시작(lifespan)이 KIS 시세 모드일 때만 `enable(path)` 로 켠다.
- *온전한 하루* (09:05 이전~15:20 이후 봉, 모두 그 날짜)만 저장한다.
- 읽기/쓰기 실패는 전부 '캐시 없음' 으로 처리한다 — 매매 루프를 막지 않는다.
- 시세 자료만 다룬다. 주문·계좌 정보 없음.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

_log = logging.getLogger("autotrade.minute_bar_store")
_VERSION = 1
_KEEP_DAYS = 10
_dir: Path | None = None


def enable(path: Path | str | None) -> None:
    """저장 폴더를 지정해 켠다. None 이면 끈다."""
    global _dir
    _dir = Path(path) if path else None


def enabled() -> bool:
    return _dir is not None


def _file(symbol: str) -> Path | None:
    s = str(symbol)
    return _dir / f"{s}.json" if _dir is not None and s.isalnum() else None


def _read(symbol: str, interval: int) -> dict[str, list[dict]]:
    f = _file(symbol)
    if f is None:
        return {}
    try:
        raw = json.loads(f.read_text(encoding="utf-8"))
        if raw.get("v") != _VERSION or raw.get("n") != interval or not isinstance(raw["days"], dict):
            return {}
        return raw["days"]
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def load(symbol: str, date: str, interval: int) -> list[dict] | None:
    bars = _read(symbol, interval).get(date)
    if not isinstance(bars, list) or not bars:
        return None
    ok = all(isinstance(b, dict) and b.get("d") == date and {"t", "o", "h", "l", "c", "v"} <= set(b)
             for b in bars)
    return bars if ok else None


def is_complete_day(minute_bars: list[dict], date: str) -> bool:
    if not minute_bars or any(b["d"] != date for b in minute_bars):
        return False
    times = [b["t"] for b in minute_bars]
    return min(times) <= "090500" and max(times) >= "152000"


def save(symbol: str, date: str, interval: int, bars: list[dict]) -> None:
    f = _file(symbol)
    if f is None or not bars:
        return
    try:
        days = {**_read(symbol, interval), date: bars}
        days = {d: days[d] for d in sorted(days)[-_KEEP_DAYS:]}
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"v": _VERSION, "n": interval, "days": days}), encoding="utf-8")
        os.replace(tmp, f)
    except OSError as exc:
        _log.info("[bar-store] save failed: %s", type(exc).__name__)


def drop(symbol: str) -> None:
    f = _file(symbol)
    try:
        if f is not None:
            f.unlink(missing_ok=True)
    except OSError:
        pass


__all__ = ["enable", "enabled", "load", "save", "drop", "is_complete_day"]
