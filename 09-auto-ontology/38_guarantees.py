"""38장. 결합한 정의(results38/combined.yaml)로 39장의 엔진 보장 측정을 다시 돌린다 (LLM 불필요, 모두 롤백)

    uv run python 09-auto-ontology/38_guarantees.py

같은 실행에서 손으로 쓴 세무 정의(v0.8.0)와 결합한 정의를 차례로 재고 지표를 나란히 보인다.
동시 요청 측정은 하지 않는다(39장의 --no-concurrency 와 같다). 대상 표본은 Action 마다 8개.
결합한 정의는 Function 구현 경로가 세무 정의 폴더 기준이므로, 잴 동안만 그 폴더에 임시 파일로 두고 끝나면 지운다.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TAXOS_DIR = ROOT / "03-ontology-engine" / "ontologies" / "taxos"

spec = importlib.util.spec_from_file_location("guarantees_run", ROOT / "10-benchmarks" / "guarantees" / "run.py")
gr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gr)

METRICS = [
    ("시도", lambda m: m["all"]["attempts"]),
    ("판단·실행 일치", lambda m: f"{m['all']['check_apply_same']}/{m['all']['attempts']}"),
    ("권한 위반 차단", lambda m: f"{m['role']['blocked']}/{m['role']['attempts']}"),
    ("상태 위반 차단", lambda m: f"{m['state']['blocked']}/{m['state']['attempts']}"),
    ("차단 시 무변경", lambda m: f"{m['all']['not_executed_unchanged']}/{m['all']['not_executed']}"),
    ("요청 기록", lambda m: f"{m['all']['request_logged']}/{m['all']['attempts']}"),
    ("변경 기록", lambda m: f"{m['exec']['rows_logged']}/{m['exec']['rows_changed']}"),
    ("멱등 재전송", lambda m: f"{m['exec']['replay_ok']}/{m['exec']['completed']}"),
]


def measure(path: Path, k: int = 8) -> dict:
    gr.path_of = lambda d: path
    r = gr.run_domain("taxos", k)
    r["metrics"] = defaultdict(Counter, {k2: Counter(v) for k2, v in r["metrics"].items()})
    return r


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    combined = (HERE / "results38" / "combined.yaml").read_text(encoding="utf-8")
    tmp = TAXOS_DIR / "_combined38.yaml"
    tmp.write_text(combined, encoding="utf-8")
    try:
        ref = measure(TAXOS_DIR / "ontology.yaml")
        got = measure(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"{'지표':14} {'세무 정의 v0.8.0':>18} {'결합한 정의':>14}")
    for label, f in METRICS:
        print(f"{label:14} {str(f(ref['metrics'])):>18} {str(f(got['metrics'])):>14}")
    print(f"{'상태별 결과':14} {json.dumps(ref['metrics']['status'], ensure_ascii=False)}")
    print(f"{'':14} {json.dumps(got['metrics']['status'], ensure_ascii=False)}")
    print(f"실패 기록: 세무 정의 {len(ref['failures'])}건 · 결합한 정의 {len(got['failures'])}건")
    for x in got["failures"][:10]:
        print(f"  - {x}")
    out = HERE / "results38" / "guarantees.json"
    out.write_text(json.dumps({"targets": 8, "reference": ref, "combined": got}, ensure_ascii=False, indent=1,
                              default=str), encoding="utf-8")
    print(f"결과 → {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
