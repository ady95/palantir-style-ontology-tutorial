"""06장 공리 단계별 추론 실습 테스트 (작은 사실로 빠르게)"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

from rdflib import Graph
from rdflib.namespace import OWL, RDF, RDFS

PART2 = Path(__file__).resolve().parent.parent / "01-traditional-ontology"
sys.path.insert(0, str(PART2))

steps = importlib.import_module("06_axiom_steps")
TX, TXD = steps.TX, steps.TXD
ALL = set().union(*(add for _, add in steps.STEPS))


def test_tbox_filtering():
    bare = steps.tbox(set())
    assert not any(bare.triples((None, RDFS.subClassOf, None)))
    assert not any(bare.triples((None, OWL.equivalentClass, None)))
    assert not any(bare.triples((None, RDF.type, OWL.FunctionalProperty)))
    assert len(steps.tbox(ALL)) == len(steps.load_ontology())


def facts() -> Graph:
    g = Graph()
    c, a, e = TXD["customer/K1"], TXD["accountant/K9"], TXD["risk/K5"]
    g.add((c, RDF.type, TX.Corporation))
    g.add((c, TX.managedBy, a))
    g.add((c, TX.hasRiskEvent, e))
    g.add((e, RDF.type, TX.LateFiling))
    return g


def test_axioms_add_inferences_step_by_step():
    seen = []
    enabled: set = set()
    for _, add in steps.STEPS:
        enabled |= add
        r = steps.run_step(enabled, facts())
        seen.append((r["고객(tx:Customer)"], r["담당 고객(tx:manages)"], r["기한후신고 이력 고객"], len(r["errors"])))
    assert seen == [(0, 0, 0, 0), (1, 0, 0, 0), (1, 0, 0, 0), (1, 1, 0, 0), (1, 1, 1, 0), (1, 1, 1, 0)]


def test_disjoint_violation():
    bad = facts()
    bad.add((TXD["customer/K1"], RDF.type, TX.SimplifiedTaxpayer))
    r = steps.run_step(ALL, bad)
    assert len(r["errors"]) == 1 and "tx:SimplifiedTaxpayer" in r["errors"][0]
