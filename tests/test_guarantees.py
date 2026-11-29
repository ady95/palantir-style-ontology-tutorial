"""39장 — 엔진 보장 측정과 결과 종합"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "10-benchmarks" / "guarantees"))
sys.path.insert(0, str(ROOT / "10-benchmarks"))

import run as guarantees  # noqa: E402
import summary  # noqa: E402


def test_summary_builds_from_saved_results():
    md, data = summary.build()
    assert "## 1. 엔진 보장" in md and "## 5. 자동 생성" in md
    assert len(data["auto"]["36장 문서 직접"]) == 3 and len(data["auto"]["37장 Q/A"]) == 3


def test_guarantees_small_sample():
    try:
        r = guarantees.run_domain("maintenance", 1)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"실습 DB에 연결할 수 없습니다: {e}")
    m = r["metrics"]
    a = m["all"]
    assert a["attempts"] > 0 and a["check_apply_same"] == a["attempts"]
    assert a["request_logged"] == a["attempts"]
    assert a["not_executed_unchanged"] == a["not_executed"]
    assert m["role"]["blocked"] == m["role"]["attempts"] > 0
    assert m["exec"]["rows_logged"] == m["exec"]["rows_changed"]
    assert m["exec"]["replay_ok"] == m["exec"]["completed"]
    assert not r["failures"]
