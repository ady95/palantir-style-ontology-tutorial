"""07장 실습. 01_build_graph.py 가 만든 세무 지식그래프 살펴보기

1) 원천 CSV 행 수와 그래프의 개체 수 대조 (행 하나 = 개체 하나)
2) 술어별 트리플 수, 비어 있어서 만들지 않은 리터럴
3) 신고 R00003 주변 (신고 → 자료 제출 현황 → 자료 유형)
4) 같은 그래프를 여러 형식으로 저장했을 때 크기와 다시 읽은 트리플 수

실행: uv run python 01-traditional-ontology/07_inspect_graph.py   (01_build_graph.py 를 먼저 실행)
"""

from __future__ import annotations

import collections
import csv
import tempfile
import time
from pathlib import Path

from rdflib import Graph
from rdflib.namespace import RDF, RDFS

from common import DATA_DIR, TX, TXD, load_data, short

# 테이블 → (그래프의 타입들, 리터럴 열 → 술어)
SOURCES = {
    "accountants": ([TX.TaxAccountant, TX.Staff], {}),
    "customers": ([TX.IndividualBusiness, TX.Corporation], {}),
    "tax_returns": ([TX.TaxReturn], {"filed_at": TX.filedAt}),
    "document_types": ([TX.DocumentType], {}),
    "document_submissions": ([TX.DocumentSubmission], {"requested_at": TX.requestedAt, "submitted_at": TX.submittedAt}),
    "consultations": ([TX.Consultation], {}),
    "tasks": ([TX.Task], {}),
    "risk_events": ([TX.LateFiling, TX.PenaltyTax, TX.NoContact, TX.LateSubmission], {}),
}
SKIPPED_COLUMNS = {
    "customers": ["representative", "phone", "contracted_at"],
    "accountants": ["can_approve", "email"],
    "tasks": ["created_by", "created_at", "note"],
    "consultations": ["channel"],
}


def read(table: str) -> list[dict]:
    with open(DATA_DIR / f"{table}.csv", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def part1(g: Graph) -> None:
    print("=== 1. CSV 행 → 그래프 개체")
    print(f"{'테이블':22s} {'행':>5s} {'개체':>5s}  빈 값이라 만들지 않은 리터럴")
    for table, (classes, optional) in SOURCES.items():
        rows = read(table)
        nodes = {s for c in classes for s in g.subjects(RDF.type, c)}
        empty = ", ".join(f"{short(p)} {sum(1 for r in rows if not r[col])}" for col, p in optional.items())
        print(f"{table:22s} {len(rows):>5d} {len(nodes):>5d}  {empty}")
    print("옮기지 않은 열:", "; ".join(f"{t}({', '.join(c)})" for t, c in SKIPPED_COLUMNS.items()))


def part2(g: Graph) -> None:
    print("\n=== 2. 술어별 트리플 수")
    cnt = collections.Counter(short(p) if str(p).startswith(str(TX)) else p.n3(g.namespace_manager) for _, p, _ in g)
    for p, n in cnt.most_common():
        print(f"{p:24s} {n:>6,d}")
    print(f"{'합계':24s} {len(g):>6,d}")


def part3(g: Graph) -> None:
    print("\n=== 3. 신고 R00003 주변")
    r = TXD["return/R00003"]
    owner = next(g.subjects(TX.hasTaxReturn, r))
    print(f"{short(owner)} --hasTaxReturn--> {short(r)}")
    for p, o in sorted(g.predicate_objects(r)):
        if p != TX.hasSubmission:
            label = "rdf:type" if p == RDF.type else short(p)
            print(f"  {label:18s} {short(o)}")
    for s in sorted(g.objects(r, TX.hasSubmission)):
        doc = g.value(s, TX.documentType)
        print(f"  hasSubmission → {short(s)}  {short(doc)} {g.value(doc, RDFS.label)}  [{g.value(s, TX.submissionStatus)}]")


def part4(g: Graph) -> None:
    print("\n=== 4. 직렬화 형식 비교")
    with tempfile.TemporaryDirectory() as d:
        for fmt, ext in (("turtle", "ttl"), ("nt", "nt"), ("xml", "rdf"), ("json-ld", "jsonld")):
            path = Path(d) / f"taxos.{ext}"
            g.serialize(path, format=fmt, encoding="utf-8")
            t0 = time.perf_counter()
            n = len(Graph().parse(path, format=fmt))
            print(f"{fmt:8s} {path.stat().st_size / 1024:>8,.0f} KB  다시 읽은 트리플 {n:,}  ({time.perf_counter() - t0:.1f}초)")


def node_counts(g: Graph) -> dict[str, tuple[int, int]]:
    """테이블별 (CSV 행 수, 그래프 개체 수)"""
    return {t: (len(read(t)), len({s for c in cs for s in g.subjects(RDF.type, c)})) for t, (cs, _) in SOURCES.items()}


def main() -> None:
    g = load_data()
    part1(g)
    part2(g)
    part3(g)
    part4(g)


if __name__ == "__main__":
    main()
