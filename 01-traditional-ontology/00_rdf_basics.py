"""05장. RDF·RDFS·OWL 기초 — 작은 그래프로 트리플, 어휘, 공리, 열린 세계 가정 확인

1) RDF      : 고객 C0001 을 트리플로 적고 Turtle·N-Triples 로 직렬화
2) RDFS/OWL : 세무 온톨로지(taxos.ttl) 위에 사실 몇 개만 넣고 OWL-RL 추론
              - subClassOf, domain, inverseOf, "법인 ⊑ 일반과세자"
              - 분리 공리 위반(간이과세자인 법인) → 모순
3) 열린 세계 : - 담당자가 두 명 적힌 고객 (managedBy 는 Functional) → 모순이 아니라 "같은 사람" 추론
              - 자료 제출 기록이 없는 신고 → 추론기는 "미제출"을 결론 내지 않음, SPARQL NOT EXISTS 는 없다고 봄

실행: uv run python 01-traditional-ontology/00_rdf_basics.py   (CSV·DB 불필요, 1초 이내)
"""

from __future__ import annotations

import owlrl
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF, XSD

from common import TX, TXD, bind, load_ontology, short

PREFIX = "PREFIX tx: <https://example.org/taxos#>\n"


def c(key: str) -> URIRef:
    return TXD[f"customer/{key}"]


def a(key: str) -> URIRef:
    return TXD[f"accountant/{key}"]


def r(key: str) -> URIRef:
    return TXD[f"return/{key}"]


def rdf_example() -> Graph:
    """고객 C0001 의 일부 사실 (datasets/taxos 의 값)"""
    g = bind(Graph())
    s = c("C0001")
    g.add((s, RDF.type, TX.IndividualBusiness))
    g.add((s, RDF.type, TX.GeneralTaxpayer))
    g.add((s, TX.id, Literal("C0001")))
    g.add((s, TX.businessStatus, Literal("영업")))
    g.add((s, TX.managedBy, a("A002")))
    g.add((s, TX.hasTaxReturn, r("R00003")))
    g.add((r("R00003"), TX.period, Literal("2026-2기")))
    g.add((r("R00003"), TX.dueDate, Literal("2027-01-25", datatype=XSD.date)))
    return g


def reason(facts: Graph) -> Graph:
    """TBox + 사실 → OWL-RL 로 닫은 그래프"""
    g = load_ontology()
    g += facts
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=False).expand(g)
    return g


def types(g: Graph, s: URIRef) -> list[str]:
    return sorted(short(o) for o in g.objects(s, RDF.type) if str(o).startswith(str(TX)))


def errors(g: Graph) -> list[str]:
    """owlrl 은 모순을 발견하면 오류 메시지를 그래프에 트리플로 남긴다 (IRI 는 줄여서, 중복 제거)"""
    msgs = {str(o).replace(str(TXD), "txd:").replace(str(TX), "tx:") for _, p, o in g if str(p).endswith("#error")}
    return sorted(m.strip() for m in msgs)


def part1() -> None:
    print("=== 1. RDF: 트리플")
    g = rdf_example()
    print(f"트리플 {len(g)}개\n")
    print(g.serialize(format="turtle").strip())
    print("\n--- 같은 그래프의 N-Triples 첫 줄")
    print(sorted(g.serialize(format="nt").strip().splitlines())[0])


def part2() -> None:
    print("\n=== 2. RDFS/OWL: 적지 않은 사실을 추론이 채운다")
    f = bind(Graph())
    f.add((c("C0002"), RDF.type, TX.Corporation))          # 법인이라고만 적음
    f.add((c("C0002"), TX.managedBy, a("A001")))
    f.add((c("X1"), TX.hasTaxReturn, r("RX1")))              # 타입 없이 신고만 있음
    g = reason(f)
    print(f"C0002 (법인이라고만 적음) 타입: {types(g, c('C0002'))}")
    print(f"X1 (신고만 있음) 타입:          {types(g, c('X1'))}")
    print(f"RX1 타입:                        {types(g, r('RX1'))}")
    print(f"A001 manages C0002:              {(a('A001'), TX.manages, c('C0002')) in g}")
    print(f"A001 타입:                       {types(g, a('A001'))}")
    print(f"오류: {errors(g)}")

    print("\n--- 분리 공리: 간이과세자인 법인")
    bad = bind(Graph())
    bad.add((c("C0099"), RDF.type, TX.Corporation))
    bad.add((c("C0099"), RDF.type, TX.SimplifiedTaxpayer))
    for e in errors(reason(bad)):
        print("오류:", e)


def part3() -> None:
    print("\n=== 3. 열린 세계 가정")
    f = bind(Graph())
    f.add((c("C0003"), RDF.type, TX.IndividualBusiness))
    f.add((c("C0003"), TX.managedBy, a("A003")))
    f.add((c("C0003"), TX.managedBy, a("A004")))             # managedBy 는 FunctionalProperty
    g = reason(f)
    print("C0003 담당자 A003, A004 (managedBy 는 Functional)")
    print(f"  A003 owl:sameAs A004: {(a('A003'), OWL.sameAs, a('A004')) in g}")
    print(f"  오류: {errors(g)}")

    f.add((a("A003"), RDF.type, TX.TaxAccountant))
    f.add((a("A004"), RDF.type, TX.Staff))                   # 세무사와 실무자는 분리
    print("A003 은 세무사, A004 는 실무자라고 더 적으면")
    for e in errors(reason(f)):
        print("  오류:", e)

    print("\n--- 자료 제출 기록이 없는 신고")
    f = bind(Graph())
    f.add((c("C0004"), TX.hasTaxReturn, r("R90001")))        # 자료 제출 현황 없음
    g = reason(f)
    has_missing_class = any("Missing" in short(x) for x in g.subjects(RDF.type, OWL.Class))
    print(f"  온톨로지에 '미제출' 클래스가 있는가: {has_missing_class}")
    print(f"  R90001 타입 (추론 후): {types(g, r('R90001'))}")
    q = PREFIX + "SELECT ?r WHERE { ?c tx:hasTaxReturn ?r FILTER NOT EXISTS { ?r tx:hasSubmission ?s } }"
    print(f"  SPARQL NOT EXISTS 결과: {[short(row.r) for row in g.query(q)]}")


def main() -> None:
    part1()
    part2()
    part3()


if __name__ == "__main__":
    main()
