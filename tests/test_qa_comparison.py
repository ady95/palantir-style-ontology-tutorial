"""3장 — 같은 질문을 네 방식으로 (LLM 없이 확인할 수 있는 부분)"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qa_comparison_run", ROOT / "10-benchmarks" / "qa_comparison" / "run.py")
qa = importlib.util.module_from_spec(spec)
sys.modules["qa_comparison_run"] = qa
spec.loader.exec_module(qa)


def test_report_builds_from_saved_results():
    md = qa.report(ROOT / "10-benchmarks" / "qa_comparison" / "results" / "runs.jsonl")
    for name in ("rag", "graph", "sql", "ontology"):
        assert f"| {name} |" in md


def test_snapshot_sources():
    docs = qa.customer_docs()
    assert len(docs) == 200 and docs[0].id == "C0001"
    agent = qa.GraphAgent(None, qa.AS_OF, "t", qa.load_graph())
    assert agent.call("run_sparql", {"query": "DELETE WHERE { ?s ?p ?o }"}) == {"error": "읽기 전용입니다"}
    q = "PREFIX tx: <https://example.org/taxos#> SELECT (COUNT(?r) AS ?n) WHERE { ?r a tx:TaxReturn }"
    assert int(agent.call("run_sparql", {"query": q})["rows"][0]["n"]) > 0


def test_prepare_targets():
    from minionto import OntologyClient
    try:
        c = OntologyClient.open(qa.TAXOS, today=qa.AS_OF)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"실습 DB에 연결할 수 없습니다: {e}")
    with c:
        with c.conn.transaction(force_rollback=True):
            truth, stale, dup, appr = qa.prepare(c)
            assert stale not in truth and len(truth) == 10
            assert c.conn.execute(qa.ACTIVE_TASK, [dup["return_id"]]).fetchone()
            assert not c.conn.execute(qa.ACTIVE_TASK, [appr["return_id"]]).fetchone()
            risk = c.conn.execute("SELECT risk_level FROM customers WHERE customer_id = %s",
                                  [appr["customer_id"]]).fetchone()["risk_level"]
            assert risk == "높음"
