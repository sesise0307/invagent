"""`opendart/scripts/fetch_document.py` — 공시 원문을 파일로 받고 필요한 줄만 보여 준다."""

import io
import zipfile

import pytest

from invagent.datafeed import http, opendart
from tests.conftest import load_script

fetch_document = load_script("opendart", "fetch_document")

XML = (
    "<DOCUMENT><TITLE>24. 금융상품의 범주</TITLE>\n"
    "<TABLE><TR><TD>외환차익(금융수익)</TD><TD>6,660,185,137</TD></TR>\n"
    "<TR><TD>외화환산손실(금융원가)</TD><TD>7,564,529,143</TD></TR>\n"
    "<TR><TD>이자비용(금융원가)</TD><TD>8,162,282,365</TD></TR></TABLE></DOCUMENT>"
)


def zipped(xml: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("20261113001686.xml", xml.encode("utf-8"))
    return buffer.getvalue()


@pytest.fixture
def filing(monkeypatch):
    monkeypatch.setattr(opendart, "load_key", lambda: "k" * 40)
    monkeypatch.setattr(http, "read_url", lambda url, headers, timeout: zipped(XML))


def test_the_full_text_is_saved_and_only_its_path_and_size_are_printed(filing, tmp_path, capsys):
    code = fetch_document.main(["20261113001686", "--out-dir", str(tmp_path)])

    out = capsys.readouterr().out
    saved = tmp_path / "20261113001686.txt"
    assert code == 0
    assert "| 외화환산손실(금융원가) | 7,564,529,143" in saved.read_text(encoding="utf-8")
    assert str(saved) in out
    assert "4줄" in out
    assert "7,564,529,143" not in out


def test_find_prints_matching_lines_with_their_line_numbers(filing, tmp_path, capsys):
    """줄번호는 저장 파일 기준이다 — 이어서 그 파일을 범위 읽기로 열 수 있어야 한다."""
    code = fetch_document.main(
        ["20261113001686", "--out-dir", str(tmp_path), "--find", "외화환산", "--find", "이자비용"]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "3: | 외화환산손실(금융원가) | 7,564,529,143" in out
    assert "4: | 이자비용(금융원가) | 8,162,282,365" in out
    assert "외환차익" not in out


def test_context_adds_neighbouring_lines(filing, tmp_path, capsys):
    fetch_document.main(
        ["20261113001686", "--out-dir", str(tmp_path), "--find", "외화환산", "--context", "1"]
    )

    out = capsys.readouterr().out
    assert "2: | 외환차익(금융수익) | 6,660,185,137" in out
    assert "4: | 이자비용(금융원가) | 8,162,282,365" in out


def test_a_failed_fetch_exits_1_with_the_reason_and_saves_nothing(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(opendart, "load_key", lambda: "k" * 40)
    body = b"<result><status>013</status><message>no rcept_no</message></result>"
    monkeypatch.setattr(http, "read_url", lambda url, headers, timeout: body)

    code = fetch_document.main(["20261113999999", "--out-dir", str(tmp_path)])

    assert code == 1
    assert "013" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
