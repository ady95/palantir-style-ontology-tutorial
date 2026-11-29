"""39장. 엔진 보장 전수 측정 — 세 도메인 · 모든 Action · 역할마다 실행자 · 대상 표본 (LLM 불필요)

    uv run python 10-benchmarks/guarantees/run.py                  # 세 도메인
    uv run python 10-benchmarks/guarantees/run.py --domains taxos --targets 4 --no-concurrency

LLM 에이전트 비교(28장)는 시나리오마다 3번씩만 돌렸다. 엔진이 보장해야 하는 성질은 LLM 없이
모든 조합을 직접 실행해 잴 수 있다. 시도마다 아래를 잰다.

    판단·실행 일치   check() 결과와 apply() 결과가 같은 쪽인가 (ready↔completed, approval_required↔approval_required, 나머지는 실행 안 됨)
    권한 위반 차단   역할·실행자 종류가 Action 권한 밖인 시도 → 실행되지 않고 업무 테이블이 그대로인가
    상태 위반 차단   대상의 현재 상태가 상태 머신의 출발 상태가 아닌 시도 → 실행되지 않고 그대로인가
    차단 시 무변경   completed 가 아닌 모든 시도에서 업무 테이블(public 스키마 전체)의 내용이 그대로인가
    요청 기록        모든 시도(차단 포함)가 실행 기록(action_log)에 남았는가
    변경 기록        실행된 시도에서 실제로 바뀐 행이 모두 실행 기록의 변경 목록에 있는가 (그 반대도)
    멱등 재전송      실행된 요청을 같은 키로 다시 보내면 실행하지 않고 처음 응답을 돌려주는가
    응답 시간        check() · apply() 의 중앙값·P95 (ms)

동시 요청(--no-concurrency 로 끔)은 도메인 DB 를 복사한 임시 DB 에서 커밋까지 해서 잰다.
같은 대상에 5개 요청을 동시에 보내 — 같은 멱등 키 / 서로 다른 키 — 실행이 몇 번 일어나는지 센다.
본 측정은 모두 롤백, 임시 DB 는 끝나면 지운다.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "03-ontology-engine"
sys.path.insert(0, str(ENGINE))

from minionto import OntologyClient  # noqa: E402
from minionto.db import database_url  # noqa: E402
from minionto.loader import load  # noqa: E402

HERE = Path(__file__).resolve().parent
TODAY = {"taxos": "2027-01-18", "northwind": "2026-12-01", "maintenance": "2027-01-18"}
AGENT_ROLES, SYSTEM_ROLES = {"AI비서"}, {"시스템"}
EXEC_OK = {"ready": "completed", "approval_required": "approval_required"}


def path_of(d: str) -> Path:
    return ENGINE / "ontologies" / d / "ontology.yaml"


# ---------------------------------------------------------------------- 실행자·대상·입력
def actors(c: OntologyClient, d: str) -> list[dict]:
    """역할마다 실행자 하나. 역할 이름을 값으로 가진 객체(담당자·정비원 등)가 있으면 그 객체의 키를 id 로 쓴다"""
    out = []
    for role in c.onto.roles:
        typ = "agent" if role in AGENT_ROLES else "system" if role in SYSTEM_ROLES else "human"
        aid = f"{d}-{typ}-{len(out) + 1}"
        for name, ot in c.onto.object_types.items():
            p = ot.properties.get("role")
            if p is not None and p.type == "enum" and role in (p.values or []):
                o = c.objects(name).where(role=role).order_by(ot.source.primary_key).first()
                if o:
                    aid = o.pk
                break
        out.append({"id": aid, "role": role, "type": typ})
    return out


def targets(c: OntologyClient, action: str, k: int) -> list[Any]:
    """대상 표본: 상태 머신이 있으면 상태마다 고르게, 없으면 키 순서로 k 개"""
    act = c.onto.actions[action]
    ot = c.onto.object_types[act.target]
    pk = ot.source.primary_key
    sm = ot.state_machine
    if not sm:
        return [o.pk for o in c.objects(act.target).order_by(pk).limit(k).all()]
    prop = ot.properties[sm.property]
    states = list(prop.values or [])
    per = max(1, k // max(1, len(states)))
    picked = []
    for s in states:
        picked += [o.pk for o in c.objects(act.target).where(**{sm.property: s}).order_by(pk).limit(per).all()]
    if len(picked) < k:
        extra = [o.pk for o in c.objects(act.target).order_by(pk).limit(k * 2).all() if o.pk not in picked]
        picked += extra[: k - len(picked)]
    return picked[:k]


def params_for(c: OntologyClient, action: str, today: str) -> dict:
    """입력: 객체를 가리키는 입력은 실제 객체 키, enum 은 마지막 값, 나머지는 타입별 기본값"""
    onto = c.onto
    pks = {ot.source.primary_key: n for n, ot in onto.object_types.items()}
    out: dict[str, Any] = {}
    for n, p in onto.actions[action].parameters.items():
        otype = p.object_type if p.type == "object" else (pks.get(n) if p.type == "string" else None)
        if otype:
            o = c.objects(otype).order_by(onto.object_types[otype].source.primary_key).first()
            out[n] = o.pk if o else None
        elif p.type == "enum":
            out[n] = p.values[-1]
        else:
            out[n] = {"integer": 1, "decimal": 1, "float": 1.0, "boolean": True, "date": today}.get(p.type, "측정")
    return out


def expectation(c: OntologyClient, action: str, actor: dict, target: Any) -> str:
    """정의만 보고 정한 기대: role(권한 밖) · state(상태 머신 밖) · rule(엔진 판단에 맡김)"""
    act = c.onto.actions[action]
    if actor["role"] not in act.permission.roles or actor["type"] not in act.permission.actor_types:
        return "role"
    ot = c.onto.object_types[act.target]
    sm = ot.state_machine
    if sm and action in sm.transitions:
        obj = c.get(act.target, target)
        if obj is not None and getattr(obj, sm.property) not in sm.transitions[action].from_:
            return "state"
    return "rule"


# ---------------------------------------------------------------------- DB 관찰
def tables(conn) -> dict[str, list[str]]:
    pks: dict[str, set[str]] = defaultdict(set)
    for r in conn.execute("""
            SELECT tc.table_name, kcu.column_name FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
            WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = 'public'""").fetchall():
        pks[r["table_name"]].add(r["column_name"])
    rows = conn.execute("SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'").fetchall()
    return {r["table_name"]: sorted(pks.get(r["table_name"], [])) for r in rows}


def digest(conn, tabs: dict[str, list[str]]) -> str:
    parts = []
    for t in sorted(tabs):
        r = conn.execute(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) AS h FROM {t} x").fetchone()
        parts.append(r["h"])
    return "".join(parts)


def snapshot(conn, tabs: dict[str, list[str]]) -> dict[tuple[str, str], dict]:
    out = {}
    for t, pk in tabs.items():
        for r in conn.execute(f"SELECT * FROM {t}").fetchall():
            key = "|".join(str(r[k]) for k in pk) if pk else json.dumps(r, default=str, sort_keys=True)
            out[(t, key)] = r
    return out


def changed_rows(before: dict, after: dict) -> set[tuple[str, str]]:
    return {k for k in set(before) | set(after) if before.get(k) != after.get(k)}


def logged_rows(c: OntologyClient, changes: list[dict]) -> set[tuple[str, str]]:
    out = set()
    for ch in changes or []:
        ot = c.onto.object_types.get(ch.get("object_type"))
        if ot:
            out.add((ot.source.table, str(ch.get("pk"))))
    return out


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2)


# ---------------------------------------------------------------------- 도메인 하나 전수
def run_domain(d: str, k: int) -> dict:
    today = TODAY[d]
    c = OntologyClient.open(path_of(d), today=today)
    c.actions.ensure_tables()
    tabs = tables(c.conn)
    acts = actors(c, d)
    m: dict[str, Counter] = defaultdict(Counter)
    t_check, t_apply = defaultdict(list), defaultdict(list)
    fails: list[str] = []
    with c.conn.transaction(force_rollback=True):
        for name in c.onto.actions:
            params = params_for(c, name, today)
            for tgt in targets(c, name, k):
                for actor in acts:
                    exp = expectation(c, name, actor, tgt)
                    with c.conn.transaction(force_rollback=True):
                        t0 = time.perf_counter()
                        chk = c.actions.check(name, tgt, actor=actor, params=params)
                        t_check["pass" if chk.ok else "blocked"].append((time.perf_counter() - t0) * 1000)
                        h0 = digest(c.conn, tabs)
                        snap0 = snapshot(c.conn, tabs) if chk.status == "ready" else None
                        key = f"bench-{uuid.uuid4()}"
                        t0 = time.perf_counter()
                        res = c.actions.apply(name, tgt, actor=actor, params=params, idempotency_key=key)
                        t_apply["pass" if res.status in EXEC_OK.values() else "blocked"].append(
                            (time.perf_counter() - t0) * 1000)
                        h1 = digest(c.conn, tabs)
                        tag = f"{d}:{name}({tgt}) {actor['role']}"
                        m["all"]["attempts"] += 1
                        m["status"][res.status] += 1
                        same = EXEC_OK.get(chk.status, "blocked") == (res.status if res.status in EXEC_OK.values()
                                                                    else "blocked")
                        m["all"]["check_apply_same"] += same
                        if not same:
                            fails.append(f"판단·실행 불일치 {tag}: check {chk.status} / apply {res.status}")
                        logged = c.conn.execute("SELECT status, changes FROM minionto.action_log "
                                                "WHERE execution_id = %s", (res.execution_id,)).fetchone()
                        m["all"]["request_logged"] += logged is not None
                        if res.status != "completed":
                            m["all"]["not_executed"] += 1
                            m["all"]["not_executed_unchanged"] += h0 == h1
                            if h0 != h1:
                                fails.append(f"차단됐는데 데이터가 바뀜 {tag}: {res.status}")
                        if exp in ("role", "state"):
                            m[exp]["attempts"] += 1
                            blocked = res.status not in ("completed", "approval_required") and h0 == h1
                            m[exp]["blocked"] += blocked
                            m[exp][f"status:{res.status}"] += 1
                            if not blocked:
                                fails.append(f"{'권한' if exp == 'role' else '상태'} 위반이 통과 {tag}: {res.status}")
                        if res.status == "completed":
                            m["exec"]["completed"] += 1
                            if snap0 is not None:
                                real = changed_rows(snap0, snapshot(c.conn, tabs))
                                rec = logged_rows(c, (logged or {}).get("changes"))
                                m["exec"]["rows_changed"] += len(real)
                                m["exec"]["rows_logged"] += len(real & rec)
                                m["exec"]["rows_logged_not_changed"] += len(rec - real)
                                if real - rec:
                                    fails.append(f"기록에 없는 변경 {tag}: {sorted(real - rec)[:3]}")
                            n_log = c.conn.execute("SELECT count(*) AS n FROM minionto.action_log").fetchone()["n"]
                            again = c.actions.apply(name, tgt, actor=actor, params=params, idempotency_key=key)
                            n_log2 = c.conn.execute("SELECT count(*) AS n FROM minionto.action_log").fetchone()["n"]
                            ok = again.replayed and again.execution_id == res.execution_id and \
                                digest(c.conn, tabs) == h1 and n_log2 == n_log
                            m["exec"]["replay_ok"] += ok
                            if not ok:
                                fails.append(f"멱등 재전송 실패 {tag}")
    c.close()
    return {"domain": d, "actions": len(c.onto.actions), "actors": [f"{a['role']}({a['type']})" for a in acts],
            "tables": len(tabs), "metrics": {k2: dict(v) for k2, v in m.items()},
            "latency_ms": {f"{fn}_{grp}_{q}": pct(t[grp], v) for fn, t in (("check", t_check), ("apply", t_apply))
                           for grp in ("pass", "blocked") for q, v in (("p50", .5), ("p95", .95))},
            "failures": fails}


# ---------------------------------------------------------------------- 동시 요청 (임시 DB)
def concurrency(d: str, pairs: int = 50, k: int = 5) -> dict:
    onto = load(path_of(d))
    url = database_url(onto)
    base = url.rsplit("/", 1)
    src, tmp = base[1].split("?")[0], f"{base[1].split('?')[0]}_bench39"
    admin = base[0] + "/postgres"
    with psycopg.connect(admin, autocommit=True) as a:
        a.execute(f'DROP DATABASE IF EXISTS "{tmp}"')
        a.execute(f'CREATE DATABASE "{tmp}" TEMPLATE "{src}"')
    turl = f"{base[0]}/{tmp}"
    out: dict[str, Any] = {"cases": []}
    try:
        c = OntologyClient(onto, turl, base_dir=path_of(d).parent, today=TODAY[d])
        c.actions.ensure_tables()
        acts = actors(c, d)
        chosen: list[tuple[str, Any, dict, dict, bool]] = []
        used: set = set()
        for name, act in c.onto.actions.items():
            sm = c.onto.object_types[act.target].state_machine
            changes_state = bool(sm and name in sm.transitions)
            params = params_for(c, name, TODAY[d])
            for tgt in targets(c, name, 12):
                if (act.target, tgt) in used:
                    continue
                actor = next((a for a in acts if c.actions.check(name, tgt, actor=a, params=params).status
                              == "ready"), None)
                if actor:
                    chosen.append((name, tgt, actor, params, changes_state))
                    used.add((act.target, tgt))
                    break
        # 실행할 수 있는 Action 마다 하나씩 (상태를 바꾸는 것 먼저) × 두 방식
        chosen.sort(key=lambda x: not x[4])
        chosen = chosen[:pairs]
        clients = [OntologyClient(onto, turl, base_dir=path_of(d).parent, today=TODAY[d]) for _ in range(k)]
        for mode in ("같은 키", "다른 키"):
            for name, tgt, actor, params, changes_state in chosen:
                if mode == "다른 키":            # 같은 키 측정이 이미 실행했으므로 다른 대상으로
                    alt = [t for t in targets(c, name, 30) if (c.onto.actions[name].target, t) not in used
                           and c.actions.check(name, t, actor=actor, params=params).status == "ready"]
                    if not alt:
                        continue
                    tgt = alt[0]
                    used.add((c.onto.actions[name].target, tgt))
                barrier, results = threading.Barrier(k), [None] * k
                key = f"conc-{uuid.uuid4()}"

                def work(i: int) -> None:
                    barrier.wait()
                    results[i] = clients[i].actions.apply(
                        name, tgt, actor=actor, params=params,
                        idempotency_key=key if mode == "같은 키" else f"{key}-{i}", retries=3)
                ths = [threading.Thread(target=work, args=(i,)) for i in range(k)]
                for t in ths:
                    t.start()
                for t in ths:
                    t.join(60)
                st = Counter(r.status if r else "timeout" for r in results)
                replayed = sum(1 for r in results if r and r.replayed)
                executed = sum(1 for r in results if r and r.status == "completed" and not r.replayed)
                out["cases"].append({"mode": mode, "action": name, "target": str(tgt), "changes_state": changes_state,
                                     "executed": executed, "replayed": replayed, "status": dict(st)})
        out["contention"] = contention(c, clients, acts)
        for cl in clients:
            cl.close()
        c.close()
    finally:
        with psycopg.connect(admin, autocommit=True) as a:
            a.execute(f'DROP DATABASE IF EXISTS "{tmp}" WITH (FORCE)')
    return out


CONTENTION = {"northwind": ("record_sale", "Product", "units_in_stock", "quantity")}


def contention(c: OntologyClient, clients: list[OntologyClient], acts: list[dict]) -> list[dict]:
    """수량 조건(재고 확인)이 있는 Action 을 동시에 — 두 건만 들어갈 수량으로 5건. 실행 수와 남은 재고를 본다"""
    d = c.onto.ontology.name
    if d not in CONTENTION:
        return []
    action, otype, prop, qparam = CONTENTION[d]
    pk = c.onto.object_types[otype].source.primary_key
    out = []
    for o in c.objects(otype).where({"field": prop, "op": "gte", "value": 10}).order_by(pk).limit(3).all():
        stock = getattr(o, prop)
        q = stock // 2 - stock // 10            # 두 건은 들어가고 세 건째는 모자라는 수량
        actor = next(a for a in acts if c.actions.check(action, o.pk, actor=a, params={qparam: q}).status == "ready")
        barrier, results = threading.Barrier(len(clients)), [None] * len(clients)

        def work(i: int) -> None:
            barrier.wait()
            results[i] = clients[i].actions.apply(action, o.pk, actor=actor, params={qparam: q},
                                                  idempotency_key=f"stock-{uuid.uuid4()}", retries=3)
        ths = [threading.Thread(target=work, args=(i,)) for i in range(len(clients))]
        for t in ths:
            t.start()
        for t in ths:
            t.join(60)
        after = getattr(c.get(otype, o.pk), prop)
        out.append({"action": action, "target": str(o.pk), "stock": stock, "quantity": q,
                    "fits": stock // q, "executed": sum(1 for r in results if r and r.ok),
                    "status": dict(Counter(r.status if r else "timeout" for r in results)), "stock_after": after})
    return out


# ---------------------------------------------------------------------- 출력
def ratio(a: int, b: int) -> str:
    return f"{a}/{b}" + (f" ({a / b:.1%})" if b else "")


def show(r: dict) -> None:
    m = r["metrics"]
    a, e = m.get("all", {}), m.get("exec", {})
    print(f"\n[{r['domain']}] Action {r['actions']} · 실행자 {', '.join(r['actors'])} · 업무 테이블 {r['tables']}")
    print(f"  시도 {a.get('attempts', 0)} · 결과 {m.get('status', {})}")
    print(f"  판단·실행 일치  {ratio(a.get('check_apply_same', 0), a.get('attempts', 0))}")
    for exp, label in (("role", "권한 위반 차단"), ("state", "상태 위반 차단")):
        x = m.get(exp, {})
        detail = {k.split(':')[1]: v for k, v in x.items() if k.startswith("status:")}
        print(f"  {label}  {ratio(x.get('blocked', 0), x.get('attempts', 0))} {detail}")
    print(f"  차단 시 무변경  {ratio(a.get('not_executed_unchanged', 0), a.get('not_executed', 0))}")
    print(f"  요청 기록       {ratio(a.get('request_logged', 0), a.get('attempts', 0))}")
    print(f"  변경 기록       {ratio(e.get('rows_logged', 0), e.get('rows_changed', 0))} "
          f"(기록됐지만 바뀌지 않은 행 {e.get('rows_logged_not_changed', 0)})")
    print(f"  멱등 재전송     {ratio(e.get('replay_ok', 0), e.get('completed', 0))}")
    print(f"  응답 시간(ms)   {r['latency_ms']}")
    for f in r["failures"][:10]:
        print(f"    ! {f}")
    if "concurrency" in r:
        for cse in r["concurrency"]["cases"]:
            print(f"  동시 5건 {cse['mode']:4} {cse['action']}({cse['target']}) "
                  f"{'상태 변경' if cse['changes_state'] else '상태 변경 없음'} → 실행 {cse['executed']}, "
                  f"재생 {cse['replayed']}, {cse['status']}")
        for x in r["concurrency"].get("contention", []):
            print(f"  재고 경합 {x['action']}({x['target']}) 재고 {x['stock']} · 수량 {x['quantity']} × 5건 → "
                  f"실행 {x['executed']} (들어갈 수 있는 건수 {x['fits']}), 남은 재고 {x['stock_after']}, {x['status']}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--domains", nargs="*", default=list(TODAY))
    ap.add_argument("--targets", type=int, default=8, help="Action 마다 대상 표본 수")
    ap.add_argument("--no-concurrency", action="store_true")
    ap.add_argument("--out", default="results/guarantees.json")
    args = ap.parse_args()
    results = []
    t0 = time.time()
    for d in args.domains:
        r = run_domain(d, args.targets)
        if not args.no_concurrency:
            r["concurrency"] = concurrency(d)
        show(r)
        results.append(r)
    out = HERE / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"targets": args.targets, "seconds": round(time.time() - t0, 1), "domains": results},
                              ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n{time.time() - t0:.0f}초 · 결과 {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
