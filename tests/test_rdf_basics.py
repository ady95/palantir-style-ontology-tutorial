"""05장 RDF·RDFS·OWL 기초 예제 테스트"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

from rdflib import Graph
from rdflib.namespace import OWL, RDF

PART2 = Path(__file__).resolve().parent.parent / "01-traditional-ontology"
sys.path.insert(0, str(PART2))

basics = importlib.import_module("00_rdf_basics")
TX = basics.TX


def test_rdf_example_roundtrip():
    g = basics.rdf_example()
    assert len(g) == 8
    again = Graph().parse(data=g.serialize(format="turtle"), format="turtle")
    assert len(again) == 8


def test_rdfs_owl_inference():
    f = Graph()
    f.add((basics.c("C0002"), RDF.type, TX.Corporation))
    f.add((basics.c("C0002"), TX.managedBy, basics.a("A001")))
    f.add((basics.c("X1"), TX.hasTaxReturn, basics.r("RX1")))
    g = basics.reason(f)
    assert basics.types(g, basics.c("C0002")) == ["tx:Corporation", "tx:Customer", "tx:GeneralTaxpayer"]
    assert basics.types(g, basics.c("X1")) == ["tx:Customer"]
    assert (basics.a("A001"), TX.manages, basics.c("C0002")) in g
    assert basics.errors(g) == []


def test_disjoint_violation_is_error():
    f = Graph()
    f.add((basics.c("C0099"), RDF.type, TX.Corporation))
    f.add((basics.c("C0099"), RDF.type, TX.SimplifiedTaxpayer))
    errs = basics.errors(basics.reason(f))
    assert len(errs) == 1 and "tx:SimplifiedTaxpayer" in errs[0]


def test_functional_property_infers_same_as_not_error():
    f = Graph()
    f.add((basics.c("C0003"), TX.managedBy, basics.a("A003")))
    f.add((basics.c("C0003"), TX.managedBy, basics.a("A004")))
    g = basics.reason(f)
    assert (basics.a("A003"), OWL.sameAs, basics.a("A004")) in g
    assert basics.errors(g) == []
    f.add((basics.a("A003"), RDF.type, TX.TaxAccountant))
    f.add((basics.a("A004"), RDF.type, TX.Staff))
    assert basics.errors(basics.reason(f))
