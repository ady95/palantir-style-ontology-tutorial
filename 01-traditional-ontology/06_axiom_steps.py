"""06장 실습. 공리를 한 묶음씩 더하며 추론 결과가 어떻게 바뀌는지 확인

taxos.ttl 에서 공리를 모두 뺀 "선언만 있는 온톨로지"에서 출발해, 공리 묶음을 하나씩 더하고
매번 전체 인스턴스 그래프(7장 변환 결과)와 합쳐 OWL-RL 추론을 돌린다.

  0 선언만       클래스·속성 선언과 레이블
  1 +계층        rdfs:subClassOf ("법인 ⊑ 일반과세자" 포함)
  2 +정의역·치역  rdfs:domain, rdfs:range
  3 +역관계      owl:inverseOf
  4 +정의 클래스  owl:equivalentClass (기한후신고·연락두절 이력 고객)
  5 +분리·함수적  owl:disjointWith, owl:FunctionalProperty → 일관성 확인
  마지막에 "간이과세자인 법인" 사실 하나를 넣어 모순을 확인한다.

실행: uv run python 01-traditional-ontology/06_axiom_steps.py   (단계마다 약 10초)
"""

from __future__ import annotations

import time

import owlrl
from rdflib import BNode, Graph, URIRef
from rdflib.namespace import OWL, RDF, RDFS

from common import TX, TXD, bind, load_data, load_ontology

PREFIX = "PREFIX tx: <https://example.org/taxos#>\n"

STEPS = [
    ("0 선언만", set()),
    ("1 +계층", {RDFS.subClassOf}),
    ("2 +정의역·치역", {RDFS.domain, RDFS.range}),
    ("3 +역관계", {OWL.inverseOf}),
    ("4 +정의 클래스", {OWL.equivalentClass}),
    ("5 +분리·함수적", {OWL.disjointWith, OWL.FunctionalProperty}),
]
AXIOM_PREDICATES = {RDFS.subClassOf, RDFS.domain, RDFS.range, OWL.inverseOf, OWL.equivalentClass, OWL.disjointWith}

METRICS = {
    "고객(tx:Customer)": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:Customer }",
    "일반과세자인 법인": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:GeneralTaxpayer, tx:Corporation }",
    "위험 이벤트(tx:RiskEvent)": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:RiskEvent }",
    "담당자(tx:Accountant)": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:Accountant }",
    "담당 고객(tx:manages)": "SELECT (COUNT(*) AS ?n) WHERE { ?a tx:manages ?c }",
    "기한후신고 이력 고객": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:LateFiler }",
    "연락두절 이력 고객": "SELECT (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a tx:UnreachableCustomer }",
}


def bnode_closure(g: Graph, start) -> set:
    """빈 노드로 이어진 공리 구조(제약·교집합·리스트)의 트리플을 모은다"""
    out, todo, seen = set(), [start], set()
    while todo:
        n = todo.pop()
        if n in seen or not isinstance(n, BNode):
            continue
        seen.add(n)
        for t in g.triples((n, None, None)):
            out.add(t)
            todo.append(t[2])
    return out


def tbox(enabled: set) -> Graph:
    """taxos.ttl 에서 enabled 에 없는 공리를 뺀 TBox"""
    full = load_ontology()
    g = bind(Graph())
    skip = set()
    for s, p, o in full.triples((None, OWL.equivalentClass, None)):
        skip |= bnode_closure(full, o)
    for s, p, o in full:
        if (s, p, o) in skip and OWL.equivalentClass not in enabled:
            continue
        if p in AXIOM_PREDICATES and p not in enabled:
            continue
        if p == RDF.type and o == OWL.FunctionalProperty and OWL.FunctionalProperty not in enabled:
            continue
        g.add((s, p, o))
    return g


def reason(g: Graph) -> float:
    t0 = time.perf_counter()
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=False).expand(g)
    return time.perf_counter() - t0


def count(g: Graph, q: str) -> int:
    return int(next(iter(g.query(PREFIX + q)))[0])


def errors(g: Graph) -> list[str]:
    msgs = {str(o).replace(str(TXD), "txd:").replace(str(TX), "tx:") for _, p, o in g if str(p).endswith("#error")}
    return sorted(m.strip() for m in msgs)


def run_step(enabled: set, data: Graph, extra: Graph | None = None) -> dict:
    t = tbox(enabled)
    g = bind(Graph())
    g += t
    g += data
    if extra is not None:
        g += extra
    n_tbox, n_before = len(t), len(g)
    sec = reason(g)
    row = {"tbox": n_tbox, "before": n_before, "after": len(g), "sec": sec, "errors": errors(g)}
    row.update({k: count(g, q) for k, q in METRICS.items()})
    return row


def main() -> None:
    data = load_data()
    print(f"인스턴스 트리플 {len(data):,}개\n")
    enabled: set = set()
    rows = []
    for name, add in STEPS:
        enabled |= add
        row = run_step(enabled, data)
        rows.append((name, row))
        print(f"{name:14s} TBox {row['tbox']:>4d}  트리플 {row['before']:>7,d} → {row['after']:>7,d}  "
              f"({row['sec']:.1f}초)  오류 {len(row['errors'])}")

    print(f"\n{'항목':24s}" + "".join(f"{n.split()[0]:>7s}" for n, _ in rows))
    for k in METRICS:
        print(f"{k:24s}" + "".join(f"{r[k]:>7,d}" for _, r in rows))

    print("\n--- 모든 공리 + '간이과세자인 법인' 사실 하나")
    corp = sorted(data.subjects(RDF.type, TX.Corporation))[0]
    bad = Graph()
    bad.add((corp, RDF.type, TX.SimplifiedTaxpayer))
    row = run_step(enabled, data, bad)
    for e in row["errors"]:
        print("오류:", e)


if __name__ == "__main__":
    main()
