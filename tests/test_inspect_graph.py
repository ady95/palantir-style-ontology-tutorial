"""07장 지식그래프 살펴보기 테스트"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

from rdflib import Graph

PART2 = Path(__file__).resolve().parent.parent / "01-traditional-ontology"
sys.path.insert(0, str(PART2))

build = importlib.import_module("01_build_graph")
inspect = importlib.import_module("07_inspect_graph")


def test_every_row_becomes_one_node():
    g = build.build()
    for table, (rows, nodes) in inspect.node_counts(g).items():
        assert rows == nodes, table


def test_turtle_roundtrip():
    g = build.build()
    again = Graph().parse(data=g.serialize(format="turtle"), format="turtle")
    assert len(again) == len(g) == 17261
