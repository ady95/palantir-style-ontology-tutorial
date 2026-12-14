"""OWL 추론 결과를 업무에 쓰기 — 고객 분류(CustomerSegment) 동기화 (30장)

    uv run python 06-hybrid-ontology/segments.py plan [-v]     # 할 일만 계산 (바꾸지 않음)
    uv run python 06-hybrid-ontology/segments.py sync          # 시스템 Action 으로 반영

    운영 DB ──(매핑, 엔진 경유)──▶ RDF ──(+ TBox, OWL-RL)──▶ 정의 클래스 소속      ← minionto.reasoning.infer
        ▲                                                        │
        └──── assign_segment / release_segment (시스템 Action) ◀─┘                ← 이 파일

원칙
1. 추론 결과를 운영 데이터에 직접 쓰지 않는다. 시스템 실행자의 Action 으로만 — 권한·실행 조건·감사 기록이 그대로.
2. 모순(OWL-RL 오류)이 있으면 아무것도 반영하지 않는다.
3. 해제는 완전한 그래프에서만. 열린 세계 가정에서 "추론되지 않음"은 "아님"이 아니다. 시스템 권한으로 전부
   내보낸 그래프(운영 데이터의 닫힌 스냅숏)일 때만, 빠진 소속을 해제로 본다.
4. 사람의 판단이 우선. 세무사가 해제한 분류는 근거가 그대로면 다시 붙이지 않는다.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from minionto.reasoning import SYSTEM, Inference, infer
from minionto.semantic import Mapping

MAPPING = Path(__file__).resolve().parent / "taxos_mapping.yaml"


def plan_segments(client, m: Mapping, inf: Inference) -> list[dict]:
    """추론 결과와 지금의 CustomerSegment 를 비교해 할 일을 만든다 (바꾸지 않음)"""
    if inf.errors:
        raise ValueError(f"OWL 모순 {len(inf.errors)}건 — 추론 결과를 반영하지 않습니다: {inf.errors[0][:120]}")
    rows = [o.properties for o in client.objects("CustomerSegment").all()]
    active = {(r["customer_id"], r["segment"]): r for r in rows if r["status"] == "유효"}
    released = {}
    for r in sorted(rows, key=lambda r: str(r["assigned_at"])):
        if r["status"] == "해제":
            released[(r["customer_id"], r["segment"])] = r                  # 가장 최근 해제 기록
    plan = []
    for cls, spec in m.inferred.items():
        seg = spec["segment"]
        members = inf.members.get(cls, {})
        for pk, ev in members.items():
            evidence = ",".join(ev)
            if (pk, seg) in active:
                continue
            last = released.get((pk, seg))
            if last and last.get("released_by") not in (None, SYSTEM["id"]) and (last.get("evidence") or "") == evidence:
                plan.append({"op": "skip", "customer": pk, "segment": seg, "evidence": evidence,
                             "why": f"{last['released_by']} 이(가) 해제함 — 근거가 그대로"})
                continue
            plan.append({"op": "assign", "customer": pk, "segment": seg, "evidence": evidence})
        for (pk, s), r in active.items():
            if s == seg and pk not in members:
                if not inf.complete:                                         # 열린 세계: 모르는 것과 아닌 것
                    plan.append({"op": "keep", "customer": pk, "segment": seg,
                                 "why": "일부만 내보낸 그래프 — 추론되지 않았다고 해제하지 않음"})
                else:
                    plan.append({"op": "release", "customer": pk, "segment": seg, "segment_id": r["segment_id"]})
    return plan


def sync_segments(client, m: Mapping, inf: Inference, actor: dict | None = None) -> list[dict]:
    """계획대로 Action 을 실행한다. 실행자는 시스템. 같은 실행(run)을 다시 보내도 멱등 키로 한 번만"""
    actor = actor or SYSTEM
    run = uuid.uuid4().hex[:8]
    out = []
    for p in plan_segments(client, m, inf):
        if p["op"] == "assign":
            r = client.actions.apply("assign_segment", p["customer"], actor=actor,
                                     params={"segment": p["segment"], "inferred_by": inf.source,
                                             "evidence": p["evidence"] or None},
                                     idempotency_key=f"seg:{run}:{p['customer']}:{p['segment']}")
        elif p["op"] == "release":
            r = client.actions.apply("release_segment", p["segment_id"], actor=actor,
                                     params={"reason": f"추론 결과에서 빠짐 ({inf.source})"},
                                     idempotency_key=f"seg:{run}:{p['segment_id']}:release")
        else:
            out.append({**p, "status": p["op"]})
            continue
        out.append({**p, "status": r.status, "execution_id": r.execution_id, "messages": r.messages})
    return out


# ====================================================================== 명령줄 (예전 `python -m minionto reason plan|sync`)
def cmd_reason(args) -> int:
    """OWL 추론 → 고객 분류(CustomerSegment) 동기화 (30장). plan 은 바꾸지 않고, sync 는 시스템 Action 으로 반영"""
    from collections import Counter

    from minionto.db import load_env
    from minionto.objects import OntologyClient
    from minionto.semantic import Mapping
    load_env()
    m = Mapping.load(args.mapping)
    with OntologyClient(m.onto, args.db_url, today=args.today) as c:
        inf = infer(c, m)
        print(f"{inf.source} · 트리플 {inf.triples[0]:,} → {inf.triples[1]:,} · {inf.seconds}초 · 모순 {len(inf.errors)}건")
        for cls, n in inf.count().items():
            print(f"  {m.short(cls):26s} {n:4d}  → {m.inferred[cls]['segment']}")
        if args.op == "infer":
            return 0
        if args.op == "plan":
            plan = plan_segments(c, m, inf)
            for p in plan:
                if p["op"] != "assign" or args.verbose:
                    print(f"  {p['op']:7s} {p['customer']} {p['segment']} {p.get('why', '')}")
            print("계획: " + (", ".join(f"{k} {v}" for k, v in Counter(p["op"] for p in plan).items()) or "할 일 없음"))
            return 0
        res = sync_segments(c, m, inf)
        print("반영: " + (", ".join(f"{k} {v}" for k, v in Counter(r["status"] for r in res).items()) or "할 일 없음"))
        return 0 if all(r["status"] in ("completed", "skip", "keep") for r in res) else 1


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="OWL 추론 → 고객 분류 동기화: infer·plan·sync (30장)")
    ap.add_argument("op", choices=["infer", "plan", "sync"])
    ap.add_argument("mapping", nargs="?", default=str(MAPPING), help="매핑 파일 (기본: taxos_mapping.yaml)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--today")
    ap.add_argument("--db-url")
    return cmd_reason(ap.parse_args(argv))


__all__ = ["plan_segments", "sync_segments", "SYSTEM", "infer"]

if __name__ == "__main__":
    raise SystemExit(main())
