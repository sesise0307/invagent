"""호스트별 요청 제한 회피 — 공유 간격·동시 접속 상한, 재시도 백오프, 호스트 cool-down.

StockEasy는 짧은 시간에 요청이 몰리면 연결을 끊거나 거절한다. 서브에이전트 여러 개가
종목을 동시에 분석하면 프로세스끼리 서로를 모르고 두드리므로, 조절은 모든 요청이 지나는
`datafeed.http` 한 곳에서 한다. 간격과 동시 접속 수는 `STATE_ROOT`의 호스트별 잠금
파일(`fcntl.flock`)로 프로세스 사이에서 공유한다. 캐시 적중은 여기를 거치지 않는다.
"""

from __future__ import annotations

import json
import random
import socket
import time
import urllib.error

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from invagent.core.files import atomic_write
from invagent.datafeed.env import repo_root

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback; production runs on macOS/Linux.
    fcntl = None

# 저장소 루트 기준 `output/`은 gitignore 대상이다.
STATE_ROOT = repo_root() / "output" / ".cache" / "ratelimit"

# 같은 호스트로 나가는 요청 시작 사이의 최소 간격과 동시 요청 수 상한. 실제 한도는
# 공개돼 있지 않다 — 거절 로그를 보고 조정한다.
MIN_INTERVAL_SECONDS = 0.5
MAX_CONCURRENT_PER_HOST = 2

# 일시 거절로 보는 상태 코드. 401은 쿠키 문제라 재시도해도 같다.
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})
MAX_ATTEMPTS = 3
# 첫 대기 1초, 이후 두 배. 서버가 `Retry-After`를 주면 그 값을 따르되 상한을 둔다.
BACKOFF_BASE_SECONDS = 1.0
MAX_WAIT_SECONDS = 30.0
# 재시도를 다 써도 거절되면 그 호스트는 이만큼 아무도 부르지 않는다. 한도에 걸린 채 계속
# 두드리면 차단이 길어지고, 그동안 일봉은 Naver 대체 경로로 간다.
COOLDOWN_SECONDS = 120.0
# cool-down 파일·메시지에 남기는 실패 사유의 최대 길이. 오류 문자열은 길이가 제각각이다.
REASON_MAX_CHARS = 80

# 호스트별로 기본값을 덮어쓰는 한도. StockEasy는 2026-10-05에 순차 실행으로도 분당 30~40건에서
# 연결을 끊었고, 2분 cool-down 뒤 다시 부르면 차단이 연장됐다 — 분당 20건 이하·한 번에 하나·
# 1시간 대기로 잡는다 — 10분 대기도 짧았다(2026-10-16 15:08 KST에 끊긴 뒤 15:44 요청도 끊겼다).
#
# `login_budget`/`login_window`: 최근 `login_window`초 안의 로그인 요청(재시도 포함)이 `login_budget`건이면
# 더 보내지 않는다. 2026-10-16 StockEasy는 무인증 시장 지표는 주면서 이 세션의 로그인 요청만 끊었다
# (쿠키 없이 보내면 401이 바로 왔다). 같은 날 오후 브라우저는 다시 열려 KST 하루 한도는 아니다 — 일정 시간
# 차단인지 최근 구간 누적 한도인지는 아직 모른다. 둘 다 몰린 대량 요청이 부르므로 이동 구간으로 센다.
# 숫자는 추정이다(전날 밤 보고서 146종목 재산출이 73종목 근처에서 끊김). 60건에서 시작해 2026-10-19 사용자 결정으로
# 70건 — 종목 분석 한 번이 60건 끝에서 끊겼다. 2026-10-21 같은 이유(종목 분석 중 70건 소진)로 80건, 2026-10-28 사용자 결정으로 90건,
# 2026-11-04 사용자 결정으로 100건(데일리 브리핑 뒤 추가 조회가 90건 끝에서 끊김).
# 2026-11-09 06:02 KST 로그인 요청이 57분 동안 74건 성공한 뒤 끊겼다(6시간 100건 예산은 그 전에 걸리지 않음) —
# 서버 한도를 1시간 약 75건으로 보고, 사용자 결정(2026-11-08)으로 1시간 60건으로 바꿨다. 6시간 구간은 폐기.
# 2026-12-04 사용자 결정으로 1시간 70건 — 종목 분석 한 번이 60건 끝에서 끊겼다(서버 추정 한도 75건 아래).
# 다음 차단 때 `request_log`를 보고 조정한다.
HOST_LIMITS = {
    "stockeasy.intellio.kr": {
        "min_interval": 8.0,
        "max_concurrent": 1,
        "cooldown": 3600.0,
        "login_budget": 70,
        "login_window": 3600.0,
        # 서버가 연결을 끊으면 재시도 없이 바로 cool-down — 끊긴 뒤 재시도가 차단을 늘렸다
        # (2026-10-05, 2026-11-09 06:02 KST). 사용자 결정 2026-11-08. 시간 초과·DNS 실패는 해당 없음.
        "cool_on_drop": True,
    },
}
# 요청 기록 보관 기간. 예산 구간보다 길게 둬 차단 직전 이력을 남긴다.
REQUEST_LOG_RETENTION_SECONDS = 48 * 3600.0



def _limit(host: str, key: str, default: float) -> float:
    return HOST_LIMITS.get(host, {}).get(key, default)

_sleep = time.sleep
_now = time.time


class CoolingDown(Exception):
    """호스트가 cool-down 중이라 요청하지 않았다."""


class BudgetExhausted(CoolingDown):
    """최근 구간의 로그인 요청 예산을 다 써서 요청하지 않았다. cool-down처럼 캐시 대체를 탄다."""


def _jitter() -> float:
    # 여러 프로세스가 같은 순간 실패해도 같은 순간 다시 몰리지 않게 흩뜨린다.
    return random.uniform(0.0, 0.5)


def is_retryable(error: BaseException) -> bool:
    """제한·일시 장애로 보이는 실패인가."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in RETRYABLE_STATUS
    return isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError))


def is_dropped_connection(error: BaseException) -> bool:
    """서버가 연결을 끊었다 — HTTP 응답도, 시간 초과도, 이름 풀이 실패도 아니다."""
    if isinstance(error, urllib.error.HTTPError) or is_name_resolution_failure(error):
        return False
    return failure_reason(error).startswith("연결 끊김")


def is_name_resolution_failure(error: BaseException) -> bool:
    """호스트 이름을 못 풀었다 — 요청이 서버에 닿지도 않았으니 서버 한도와 무관하다.

    네트워크가 막힌 샌드박스(Codex 등)에서는 getaddrinfo가 `[Errno 8]`로 즉시 실패한다. 이걸로
    공유 cool-down 파일을 쓰면 네트워크가 멀쩡한 다른 프로세스까지 막힌다 (2026-10-14).
    """
    return isinstance(getattr(error, "reason", None), socket.gaierror) or isinstance(error, socket.gaierror)


def call_with_retry(host: str, fetch, *, authed: bool = False):
    """`fetch()`를 재시도 가능한 실패에 한해 최대 MAX_ATTEMPTS번 부른다.

    호스트가 cool-down 중이면 부르지 않고 `CoolingDown`을 던진다. 재시도를 다 써도
    거절되면 호스트를 cool-down에 넣고 마지막 오류를 그대로 던진다. cool-down은 로그인
    요청(`authed`)과 무인증 요청을 따로 센다 — StockEasy는 계정 단위로 막아 로그인 `info-tab`만
    끊고 무인증 시장 지표는 그대로 줬다(2026-10-16). 간격·동시 접속은 호스트 하나로 공유한다.
    """
    scope = cooldown_scope(host, authed=authed)
    remaining = cooldown_remaining(scope)
    if remaining > 0:
        raise CoolingDown(f"{host} 요청 제한으로 대기 중 — {remaining:.0f}초 남음 · {cooldown_reason(scope)}")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with paced(host):
                if authed:
                    check_budget(host)
                try:
                    body = fetch()
                except Exception as error:
                    record_request(host, authed=authed, ok=False, reason=failure_reason(error))
                    raise
                record_request(host, authed=authed, ok=True)
                return body
        except Exception as error:
            if not is_retryable(error):
                raise
            if attempt == MAX_ATTEMPTS or (HOST_LIMITS.get(host, {}).get("cool_on_drop") and is_dropped_connection(error)):
                if not is_name_resolution_failure(error):
                    cooldown = _limit(host, "cooldown", COOLDOWN_SECONDS)
                    start_cooldown(scope, max(cooldown, retry_after(error) or 0.0), reason=failure_reason(error))
                raise
            _sleep(wait_seconds(error, attempt))


def _logged(host: str) -> bool:
    return "login_budget" in HOST_LIMITS.get(host, {})


def _log_path(host: str) -> Path:
    return STATE_ROOT / f"{host}.requests.jsonl"


def request_log(host: str) -> list[dict]:
    """보관 중인 요청 기록, 오래된 것부터. 항목은 `{"t", "authed", "ok", "reason"?}`. 없으면 빈 리스트."""
    try:
        lines = _log_path(host).read_text().splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("t"), (int, float)):
            entries.append(entry)
    return entries


def record_request(host: str, *, authed: bool, ok: bool, reason: str = "") -> None:
    """서버에 닿은 요청 하나를 기록한다. 예산이 걸린 호스트만, 보관 기간이 지난 줄은 버린다.

    쓰기 실패는 무시한다 — 보조 장치다.
    """
    if not _logged(host):
        return
    now = _now()
    entry = {"t": now, "authed": authed, "ok": ok}
    if reason:
        entry["reason"] = reason
    with _flock(STATE_ROOT / f"{host}.requests.lock"):
        kept = [e for e in request_log(host) if now - e["t"] <= REQUEST_LOG_RETENTION_SECONDS]
        kept.append(entry)
        try:
            atomic_write(_log_path(host), "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept))
        except OSError:
            pass


def check_budget(host: str) -> None:
    """최근 `login_window`초의 로그인 요청이 `login_budget`건이면 `BudgetExhausted`를 던진다."""
    limits = HOST_LIMITS.get(host, {})
    budget, window = limits.get("login_budget"), limits.get("login_window")
    if budget is None or window is None:
        return
    now = _now()
    recent = [e["t"] for e in request_log(host) if e.get("authed") and now - e["t"] < window]
    if len(recent) >= budget:
        reopen = min(recent) + window - now
        raise BudgetExhausted(
            f"{host} 로그인 요청 예산 소진 — 최근 {window / 3600:g}시간 {len(recent)}/{budget}건 · "
            f"{reopen / 60:.0f}분 뒤 한 건씩 다시 열린다"
        )


def cooldown_scope(host: str, *, authed: bool) -> str:
    """cool-down 파일 이름의 몸통. 무인증은 호스트 그대로, 로그인 요청은 `<호스트>.authed`."""
    return f"{host}.authed" if authed else host


def _cooldown_path(host: str) -> Path:
    return STATE_ROOT / f"{host}.cooldown"


def failure_reason(error: BaseException) -> str:
    """cool-down에 들어가게 한 실패를 한 줄로. 서버 거절(HTTP)과 연결 문제를 구분하는 게 목적이다."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
        return "시간 초과"
    if isinstance(error, urllib.error.URLError):
        return f"연결 끊김: {str(error.reason)[:REASON_MAX_CHARS]}"
    return f"연결 끊김: {str(error)[:REASON_MAX_CHARS]}"


def _read_cooldown(host: str) -> dict:
    """cool-down 파일. 옛 형식(해제 시각 숫자 하나)도 읽는다."""
    try:
        text = _cooldown_path(host).read_text()
    except OSError:
        return {}
    try:
        return {"until": float(text)}
    except ValueError:
        pass
    try:
        state = json.loads(text)
        return state if isinstance(state, dict) and isinstance(state.get("until"), (int, float)) else {}
    except ValueError:
        return {}


def cooldown_remaining(host: str) -> float:
    """cool-down이 풀리기까지 남은 초. 없으면 0."""
    until = _read_cooldown(host).get("until")
    return 0.0 if until is None else max(0.0, until - _now())


def cooldown_reason(host: str) -> str:
    """cool-down에 들어간 사유와 시각. 사유가 없는 옛 파일이면 「사유 미기록」."""
    state = _read_cooldown(host)
    reason = state.get("reason")
    if not reason:
        return "사유 미기록"
    started = state.get("started")
    at = f" ({time.strftime('%H:%M:%S', time.localtime(started))} 진입)" if started else ""
    return f"사유 {reason}{at}"


def start_cooldown(host: str, seconds: float, reason: str = "") -> None:
    """호스트를 seconds 동안 cool-down에 넣고 사유를 남긴다. 쓰기 실패는 무시한다 — 보조 장치다."""
    path = _cooldown_path(host)
    now = _now()
    try:
        state = {"until": now + seconds, "started": now, "reason": reason}
        atomic_write(path, json.dumps(state, ensure_ascii=False))
    except OSError:
        pass


def retry_after(error: BaseException) -> float | None:
    """HTTP 오류의 `Retry-After`(초). 없거나 날짜 형식이면 None."""
    headers = getattr(error, "headers", None)
    raw = headers.get("Retry-After") if headers else None
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except ValueError:
        return None


def wait_seconds(error: BaseException, attempt: int) -> float:
    """attempt번째 실패 뒤 기다릴 시간."""
    hinted = retry_after(error)
    if hinted is not None:
        return min(hinted, MAX_WAIT_SECONDS)
    return min(BACKOFF_BASE_SECONDS * 2 ** (attempt - 1) + _jitter(), MAX_WAIT_SECONDS)


@contextmanager
def _flock(path: Path, *, blocking: bool = True) -> Iterator[bool]:
    """잠금 파일 하나를 잡는다. 잡았으면 True. 잠금 자체가 실패하면 잡은 셈 친다."""
    if fcntl is None:
        yield True
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+")
    except OSError:
        yield True
        return
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        except OSError:
            yield True
            return
        try:
            yield True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


@contextmanager
def _slot(host: str) -> Iterator[None]:
    """동시 요청 슬롯 하나를 잡는다. 빈 슬롯이 없으면 임의의 슬롯을 기다린다."""
    slots = int(_limit(host, "max_concurrent", MAX_CONCURRENT_PER_HOST))
    paths = [STATE_ROOT / f"{host}.slot{i}" for i in range(slots)]
    for path in paths:
        with _flock(path, blocking=False) as held:
            if held:
                yield
                return
    with _flock(random.choice(paths)):
        yield


def _wait_for_turn(host: str) -> None:
    """마지막 요청 시작에서 호스트의 최소 간격이 지나도록 기다리고 지금을 기록한다."""
    path = STATE_ROOT / f"{host}.last"
    with _flock(STATE_ROOT / f"{host}.pace"):
        try:
            last = float(path.read_text())
        except (OSError, ValueError):
            last = None
        if last is not None:
            wait = last + _limit(host, "min_interval", MIN_INTERVAL_SECONDS) - _now()
            if wait > 0:
                _sleep(wait)
        try:
            path.write_text(str(_now()))
        except OSError:
            pass


@contextmanager
def paced(host: str) -> Iterator[None]:
    """한 요청의 구간 — 슬롯을 잡고, 간격을 지킨 뒤 요청한다."""
    with _slot(host):
        _wait_for_turn(host)
        yield
