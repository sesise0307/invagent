"""OpenDART 공시검색 — 기간 안 전체 상장사 공시 목록.

`list.json`을 회사 지정 없이 부르면 기간 안 모든 공시를 접수 역순으로 준다(기간은 최대 3개월, 페이지당
100건). 보유·관심 종목 수십 개를 회사마다 따로 묻는 대신 몇 페이지로 하루치를 받아 티커로 거른다 —
2026-10-23~26 두 영업일이 1,076건·11페이지였다. 공시 종류별 상세는 `opendart` MCP의 몫이다.

공시 원문(`document.xml`)은 `fetch_document`가 받는다. MCP 도구가 정기보고서 주석을 주지 않아서다 —
2026-12-02 파마리서치 3Q 영업외손실을 주석 24(금융상품 범주별 손익)로 분해할 때 원문이 필요했다.
원문은 zip 안의 DART XML이고, 표는 행마다 한 줄·셀은 ` | `로 남긴 텍스트로 돌려준다.

인증키는 `OPENDART_API_KEY`(환경변수 → `.env`)에서 읽고 어디에도 출력하지 않는다 — MCP 서버에
넘기는 그 키다. 요청 URL에 키가 들어가지만 캐시는 URL을 해시로만 남긴다.
"""

from __future__ import annotations

import html
import io
import json
import re
import urllib.parse
import zipfile
from datetime import date

from invagent.datafeed import http
from invagent.datafeed.env import env_value

LIST_URL = "https://opendart.fss.or.kr/api/list.json"
DOCUMENT_URL = "https://opendart.fss.or.kr/api/document.xml"
KEY_ENV = "OPENDART_API_KEY"
PAGE_COUNT = 100
OK = "000"
NO_DATA = "013"


def load_key() -> str | None:
    """`OPENDART_API_KEY`를 환경변수 → 저장소 `.env` 순으로 찾는다. 값은 출력하지 않는다."""
    return env_value(KEY_ENV)


def _page_url(key: str, begin: date, end: date, page_no: int) -> str:
    query = urllib.parse.urlencode(
        {
            "crtfc_key": key,
            "bgn_de": begin.strftime("%Y%m%d"),
            "end_de": end.strftime("%Y%m%d"),
            "page_no": page_no,
            "page_count": PAGE_COUNT,
        }
    )
    return f"{LIST_URL}?{query}"


def _decode(text: str) -> dict:
    """응답 본문 → dict. 키 오류·한도 초과도 HTTP 200으로 오므로 status로 거른다.

    `013`(조회된 데이터 없음)은 실패가 아니라 빈 목록이다.
    """
    data = json.loads(text)
    status = data.get("status")
    if status == NO_DATA:
        return {"list": [], "total_page": 1}
    if status != OK:
        raise ValueError(f"OpenDART {status} {data.get('message', '')}".strip())
    return data


def fetch_filings(begin: date, end: date) -> tuple[list[dict] | None, str | None]:
    """`begin`~`end`(양끝 포함) 전체 공시. 실패하면 `(None, 사유)`."""
    key = load_key()
    if not key:
        return None, f"{KEY_ENV} 없음"
    filings: list[dict] = []
    page_no, total_page = 1, 1
    while page_no <= total_page:
        data, err = http.get_json(
            _page_url(key, begin, end, page_no), authed=False, decode=_decode
        )
        if err:
            return None, err
        filings.extend(data.get("list") or [])
        total_page = int(data.get("total_page") or 1)
        page_no += 1
    return filings, None


def _document_text(xml: str) -> str:
    """DART 원문 XML → 텍스트. 표 행·문단·제목은 줄바꿈, 셀은 ` | `로 남긴다."""
    text = re.sub(r"\s+", " ", xml)  # 원문의 줄바꿈은 서식일 뿐이다 — 행 구분은 태그로만 한다
    text = re.sub(r"<(TR|P|TITLE|BR)\b[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<(TD|TH|TE|TU)\b[^>]*>", " | ", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    text = re.sub(r"[ \t]+", " ", text)
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def _decode_document(body: bytes) -> str:
    """원문 zip → 텍스트. zip이 아니면 OpenDART 오류 응답이다 — 상태 코드를 사유로 올린다."""
    if not zipfile.is_zipfile(io.BytesIO(body)):
        reply = body[:500].decode("utf-8", "replace")
        status = re.search(r"<status>(.*?)</status>", reply)
        message = re.search(r"<message>(.*?)</message>", reply)
        if status:
            detail = f"{status.group(1)} {message.group(1) if message else ''}".strip()
        else:
            detail = "원문 zip 아님"
        raise ValueError(f"OpenDART {detail}")
    parts = []
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        for name in sorted(archive.namelist()):
            raw = archive.read(name)
            for encoding in ("utf-8", "cp949"):
                try:
                    parts.append(_document_text(raw.decode(encoding)))
                    break
                except UnicodeDecodeError:
                    continue
    return "\n".join(parts)


def fetch_document(rcept_no: str) -> tuple[str | None, str | None]:
    """접수번호 하나의 공시 원문 텍스트. 실패하면 `(None, 사유)`."""
    key = load_key()
    if not key:
        return None, f"{KEY_ENV} 없음"
    query = urllib.parse.urlencode({"crtfc_key": key, "rcept_no": rcept_no})
    return http.get_bytes(f"{DOCUMENT_URL}?{query}", authed=False, decode=_decode_document)
