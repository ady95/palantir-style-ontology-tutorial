"""39장. PoC 결과 종합 — 장마다 저장한 결과 파일을 읽어 한 표로 모은다 (DB·LLM 불필요, 다시 측정하지 않는다)

    uv run python 10-benchmarks/summary.py            # → 10-benchmarks/results/summary.md, summary.json

| 출처 | 파일 | 측정 방식 |
|---|---|---|
| 28장 에이전트 비교 | agent_comparison/results/runs_summary.md | LLM, 시나리오마다 3회 |
| 31장 네 방식 비교 | approach_comparison/results/summary.md | LLM 없음, 고정 과제 |
| 35장 재사용성 | reuse/results/measure.json, smoke.json | LLM 없음, 코드 측정·기능 점검 |
| 36장 문서 직접 추출 | ../09-auto-ontology/results/run_all_N.json | LLM, 3회 |
| 37장 Q/A 기반 생성 | ../09-auto-ontology/results37/run_N.json | LLM, 3회 |
| 39장 엔진 보장 | guarantees/results/guarantees.json | LLM 없음, 전수 |
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUTO = HERE.parent / "09-auto-ontology"


def md_table(path: Path, heading: str) -> dict[str, list[str]]:
    """마크다운 파일에서 heading 아래 첫 표를 {첫 칸: 나머지 칸} 으로 읽는다"""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, x in enumerate(lines) if x.strip().startswith("#") and heading in x)
    rows, header = {}, None
    for x in lines[start + 1:]:
        if not x.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip() for c in x.strip().strip("|").split("|")]
        if set("".join(cells)) <= set("-: "):
            continue
        if header is None:
            header = cells
            rows["__header__"] = cells[1:]
            continue
        rows[cells[0]] = cells[1:]
    return rows


def ratio(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b:.1%})" if b else "-"


def guarantees() -> list[dict]:
    p = HERE / "guarantees" / "results" / "guarantees.json"
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    out = []
    for r in data["domains"]:
        m = r["metrics"]
        a, e = m.get("all", {}), m.get("exec", {})
        cc = (r.get("concurrency") or {}).get("cases", [])
        same = [c for c in cc if c["mode"] == "같은 키"]
        diff_state = [c for c in cc if c["mode"] == "다른 키" and c["changes_state"]]
        diff_other = [c for c in cc if c["mode"] == "다른 키" and not c["changes_state"]]
        out.append({
            "domain": r["domain"], "actions": r["actions"], "attempts": a.get("attempts", 0),
            "check_apply": ratio(a.get("check_apply_same", 0), a.get("attempts", 0)),
            "role_block": ratio(m.get("role", {}).get("blocked", 0), m.get("role", {}).get("attempts", 0)),
            "state_block": ratio(m.get("state", {}).get("blocked", 0), m.get("state", {}).get("attempts", 0)),
            "unchanged": ratio(a.get("not_executed_unchanged", 0), a.get("not_executed", 0)),
            "request_logged": ratio(a.get("request_logged", 0), a.get("attempts", 0)),
            "rows_logged": ratio(e.get("rows_logged", 0), e.get("rows_changed", 0)),
            "replay": ratio(e.get("replay_ok", 0), e.get("completed", 0)),
            "conc_same_key": ratio(sum(c["executed"] == 1 for c in same), len(same)),
            "conc_state": ratio(sum(c["executed"] == 1 for c in diff_state), len(diff_state)),
            "conc_other": [f"{c['action']} 실행 {c['executed']}/5" for c in diff_other],
            "contention": [f"{x['action']} 재고 {x['stock']}·수량 {x['quantity']} → 실행 {x['executed']}"
                           f"(들어갈 수 있는 {x['fits']}), 남은 재고 {x['stock_after']}"
                           for x in (r.get("concurrency") or {}).get("contention", [])],
            "latency": r["latency_ms"], "failures": len(r["failures"])})
    return out


def auto_runs() -> dict[str, list[dict]]:
    out = {}
    for label, pat in (("36장 문서 직접", "results/run_all_*.json"), ("37장 Q/A", "results37/run_*.json")):
        rows = []
        for p in sorted(AUTO.glob(pat)):
            s = json.loads(p.read_text(encoding="utf-8"))["summary"]
            beh = s.get("behaviour") or s.get("beh") or {}
            rows.append({"run": s.get("run"), "recall": s["rules"]["recall"], "precision": s["rules"]["precision"],
                         "actions": f"{s['actions'].get('found', s['actions'].get('matched', '?'))}/{s['actions']['gold']}",
                         "judge": beh.get("rate"), "effects": beh.get("effects"),
                         "usage": s.get("usage") or s.get("tokens")})
        out[label] = rows
    return out


def build() -> tuple[str, dict]:
    g = guarantees()
    agent = md_table(HERE / "agent_comparison" / "results" / "runs_summary.md", "방식별 합계")
    approach = md_table(HERE / "approach_comparison" / "results" / "summary.md", "31장")
    measure = json.loads((HERE / "reuse" / "results" / "measure.json").read_text(encoding="utf-8"))
    smoke = json.loads((HERE / "reuse" / "results" / "smoke.json").read_text(encoding="utf-8"))
    auto = auto_runs()

    L = ["# 39장 PoC 결과 종합", "", "장마다 저장한 결과 파일을 다시 읽어 만든 표다. 다시 측정하지 않았다.", ""]
    L += ["## 1. 엔진 보장 (39장, LLM 없음, 전수)", "",
          "| 지표 | " + " | ".join(r["domain"] for r in g) + " |", "|---|" + "---|" * len(g)]
    for key, label in (("actions", "Action 수"), ("attempts", "시도 수"), ("check_apply", "판단·실행 일치"),
                       ("role_block", "권한 위반 차단"), ("state_block", "상태 위반 차단"),
                       ("unchanged", "차단 시 무변경"), ("request_logged", "요청 기록 (차단 포함)"),
                       ("rows_logged", "변경 기록 (바뀐 행)"), ("replay", "멱등 재전송"),
                       ("conc_same_key", "동시 5건 · 같은 키 → 실행 1번"),
                       ("conc_state", "동시 5건 · 다른 키 · 상태 변경 Action → 실행 1번")):
        L.append(f"| {label} | " + " | ".join(str(r[key]) for r in g) + " |")
    L.append("| 동시 5건 · 다른 키 · 상태 변경 없는 Action | "
             + " | ".join("<br>".join(r["conc_other"]) or "-" for r in g) + " |")
    L.append("| 동시 5건 · 재고 경합 (수량 조건) | "
             + " | ".join("<br>".join(r["contention"]) or "-" for r in g) + " |")
    for fn in ("check", "apply"):
        for grp, label in (("pass", "통과"), ("blocked", "차단")):
            L.append(f"| {fn} {label} 중앙값 / P95 (ms) | " + " | ".join(
                f"{r['latency'].get(f'{fn}_{grp}_p50')} / {r['latency'].get(f'{fn}_{grp}_p95')}" for r in g) + " |")
    L += ["", "## 2. 에이전트 (28장, LLM, 시나리오마다 3회)", "",
          "| 지표 | " + " | ".join(agent["__header__"]) + " |", "|---|" + "---|" * len(agent["__header__"])]
    L += [f"| {k} | " + " | ".join(v) + " |" for k, v in agent.items() if k != "__header__"]
    L += ["", "## 3. 네 방식 비교 (31장, LLM 없음)", "",
          "| 과제 | " + " | ".join(approach["__header__"]) + " |", "|---|" + "---|" * len(approach["__header__"])]
    L += [f"| {k} | " + " | ".join(v) + " |" for k, v in approach.items() if k != "__header__"]
    eng = sum(measure["share"]["engine"].values())
    L += ["", "## 4. 재사용성 (35장, LLM 없음)", "", "| 도메인 | 정의(YAML) 줄 | 도메인 코드 줄 | 범용 기능 점검 OK |",
          "|---|---|---|---|"]
    for d, v in measure["share"]["domains"].items():
        vals = list(v.values())
        ok = sum(1 for k, s in smoke.get(d, {}).items()
                 if str(s).startswith("OK") or (k == "다른 도메인 단어" and s == "없음"))   # 없음 = 섞이지 않음
        L.append(f"| {d} | {vals[0]} | {vals[1]} | {ok}/{len(smoke.get(d, {}))} |")
    L.append(f"| (공통) 엔진 코드 | {eng} 줄 | | |")
    L += ["", "## 5. 자동 생성 (36·37장, LLM, 각 3회)", "",
          "| 방식 | 회차 | 규칙 재현율 | 정밀도 | Action 찾음 | 판단 일치 | 변경 일치 |", "|---|---|---|---|---|---|---|"]
    for label, rows in auto.items():
        for r in rows:
            judge = f"{r['judge']:.1%}" if isinstance(r["judge"], (int, float)) else "-"
            L.append(f"| {label} | {r['run']} | {r['recall']} | {r['precision']} | {r['actions']} | {judge} | "
                     f"{r['effects'] or '-'} |")
    return "\n".join(L) + "\n", {"guarantees": g, "agent": agent, "approach": approach, "auto": auto}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    md, data = build()
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "summary.md").write_text(md, encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
