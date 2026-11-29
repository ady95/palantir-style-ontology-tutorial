"""39장. 측정이 헛돌지 않는지 — 엔진을 일부러 고장 내고 측정이 잡는지 본다 (돌연변이 시험)

    uv run python 10-benchmarks/guarantees/mutants.py        # maintenance·taxos, Action 마다 대상 2개

고장 세 가지: 역할 검사 생략 · 멱등 키 선점 생략 · 실행 기록 생략. 메모리 안에서만 바꾸고 바로 되돌린다.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run as g  # noqa: E402

from minionto.actions import ActionEngine  # noqa: E402

orig = {k: ActionEngine.__dict__[k] for k in ("_check_role", "_claim_key", "_log")}
MUTANTS = {
    "역할 검사 생략": ("_check_role", staticmethod(lambda act, actor: None)),
    "멱등 키 선점 생략": ("_claim_key", lambda self, *a, **k: None),
    "실행 기록 생략": ("_log", lambda self, *a, **k: None),
}


def line(r):
    m = r["metrics"]
    a, e, ro = m.get("all", {}), m.get("exec", {}), m.get("role", {})
    return (f"권한 위반 차단 {ro.get('blocked', 0)}/{ro.get('attempts', 0)} · 판단·실행 일치 "
            f"{a.get('check_apply_same', 0)}/{a.get('attempts', 0)} · 요청 기록 {a.get('request_logged', 0)}/"
            f"{a.get('attempts', 0)} · 변경 기록 {e.get('rows_logged', 0)}/{e.get('rows_changed', 0)} · 멱등 재전송 "
            f"{e.get('replay_ok', 0)}/{e.get('completed', 0)} · 실패 목록 {len(r['failures'])}건")


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
lines = []
for label, (attr, fn) in [("정상", (None, None))] + list(MUTANTS.items()):
    if attr:
        setattr(ActionEngine, attr, fn)
    for d in ("maintenance", "taxos"):
        try:
            lines.append(f"{label:10} {d:12} {line(g.run_domain(d, 2))}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"{label:10} {d:12} 측정 중 오류: {type(e).__name__}: {str(e)[:120]}")
        print(lines[-1])
    if attr:
        setattr(ActionEngine, attr, orig[attr])
(HERE / "results" / "mutants.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
