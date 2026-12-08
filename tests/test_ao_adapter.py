"""38장 — Auto Ontology 모델 YAML → MiniOnto 객체 모델 매핑 어댑터 (DB·LLM 불필요)

입력 문서는 Auto Ontology 내보내기 형식을 흉내 낸 작은 예시다 (세무 DB 의 테이블 3개).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "09-auto-ontology"))
sys.path.insert(0, str(ROOT / "03-ontology-engine"))

from ao_adapter import definition, pascal, prop_type, to_minionto  # noqa: E402

from minionto.metamodel import Ontology  # noqa: E402
from minionto.validator import validate  # noqa: E402


def col(cid, name, typ, nullable=False, samples=()):
    return {"id": cid, "name": name, "type": typ, "is_nullable": nullable, "sample_values": list(samples)}


DOC = {
    "data_layer": {
        "databases": [{"id": "db", "dialect": "postgresql", "schemas": [{"id": "s", "name": "public", "tables": [
            {"id": "t_acc", "name": "accountants", "pk": ["accountant_id"], "columns": [
                col("c1", "accountant_id", "character varying"), col("c2", "name", "character varying"),
                col("c3", "max_workload", "smallint")]},
            {"id": "t_cus", "name": "customers", "pk": [], "columns": [
                col("c4", "customer_id", "character varying"), col("c5", "company_name", "character varying"),
                col("c6", "status", "character varying", samples=["영업", "휴업", "영업"]),
                col("c7", "risk_level", "character varying", samples=["낮음", "높음"]),
                col("c8", "accountant_id", "character varying"), col("c9", "contracted_at", "date", True)]},
            {"id": "t_ret", "name": "tax_returns", "pk": ["return_id"], "columns": [
                col("c10", "return_id", "character varying"), col("c11", "customer_id", "character varying"),
                col("c12", "period", "character varying"), col("c13", "due_date", "date"),
                col("c14", "filed_at", "date", True)]},
        ]}]}],
        "foreign_keys": [{"source_column_id": "c8", "target_column_id": "c1"}],
    },
    "semantic_layer": {
        "terms": [
            {"id": "T1", "name": "Accountant", "description": "세무 담당자", "represents": ["t_acc"],
             "columns_attributes": [{"id": "a1", "name": "max workload", "column_id": "c3",
                                     "description": "담당할 수 있는 최대 고객 수"},
                                    {"id": "a0", "name": "Accountant ID", "column_id": "c1"}]},
            {"id": "T1b", "name": "Accountant copy", "represents": ["t_acc"]},
            {"id": "T2", "name": "Customer", "represents": ["t_cus"], "columns_attributes": [
                {"id": "a2", "name": "Customer accountant", "column_id": "c8"},
                {"id": "a4", "name": "Customer ID", "column_id": "c4"}]},
            {"id": "T3", "name": "Tax Return", "represents": ["t_ret"], "columns_attributes": [
                {"id": "a3", "name": "Return customer", "column_id": "c11"}]},
            {"id": "T4", "name": "Orphan", "represents": []},
        ],
        # (실제 형식) column_id = 참조하는 컬럼, column_attribute_id = 참조되는 키의 속성
        # 선언되지 않은 외래키(tax_returns.customer_id → customers.customer_id)를 Auto Ontology 가 추론
        "semantic_fks": [{"column_attribute_id": "a4", "column_id": "c11"},
                         {"column_attribute_id": "a0", "column_id": "c8"}],   # 선언 외래키(c8→c1)를 다시 확인 — 중복 아님
        "sql_attributes": {"sql": [{"id": "x1", "name": "overdue returns", "term_id": "T3",
                                    "sql": "SELECT count(*) FROM tax_returns WHERE filed_at IS NULL AND due_date < now()"}]},
    },
}


def test_helpers():
    assert pascal("Tax Return") == "TaxReturn"
    assert prop_type("character varying(10)") == "string"
    assert prop_type("timestamp with time zone") == "datetime"
    assert prop_type("tsvector") is None


def test_objects_properties_links():
    m = to_minionto(DOC, enums={("customers", "status"): ["영업", "휴업", "폐업"]},
                    pks={"customers": ["customer_id"]})
    assert set(m.object_types) == {"Accountant", "Customer", "TaxReturn"}
    tr = m.object_types["TaxReturn"]
    assert tr["source"] == {"table": "tax_returns", "primary_key": "return_id"}
    assert tr["title_property"] == "period"
    assert tr["properties"]["filed_at"] == {"type": "date"}
    assert tr["properties"]["due_date"] == {"type": "date", "required": True}
    cus = m.object_types["Customer"]["properties"]
    assert cus["status"] == {"type": "enum", "values": ["영업", "휴업", "폐업"], "required": True}   # CHECK 보강
    assert cus["risk_level"]["type"] == "string"                                                   # 보강 없음
    assert m.object_types["Accountant"]["properties"]["max_workload"]["description"] == "담당할 수 있는 최대 고객 수"
    links = {(l["from"], l["to"], l["from_key"]) for l in m.link_types.values()}
    assert links == {("Customer", "Accountant", "accountant_id"), ("TaxReturn", "Customer", "customer_id")}
    assert m.link_types["tax_return_customer"]["reverse_name"] == "tax_returns"
    kinds = {(n.kind, n.where) for n in m.notes}
    assert ("term", "Orphan") in kinds
    assert ("term", "Accountant copy") in kinds              # 같은 테이블의 두 번째 용어는 건너뜀
    assert ("pk", "Customer") in kinds                       # 내보내기에 없던 기본 키를 DB 에서 보강
    assert m.object_types["Customer"]["source"]["primary_key"] == "customer_id"
    assert ("link", "customer_accountant") not in kinds      # 선언 외래키는 추론 표시 없음
    assert ("enum", "Customer.risk_level") in kinds
    assert ("link", "tax_return_customer") in kinds          # 추론 링크 표시
    assert m.functions[0]["object_type"] == "TaxReturn"


def test_definition_validates():
    m = to_minionto(DOC, pks={"customers": ["customer_id"]})
    onto = Ontology.model_validate(definition(m))
    rep = validate(onto)
    assert rep.ok, [str(i) for i in rep.errors]


# ---------------------------------------------------------------------------
# 세무 정의 전체로 흉내 낸 내보내기 → 변환 → 이름 맞춤 → 운영 계층 결합
# ---------------------------------------------------------------------------
import yaml  # noqa: E402

from ao_adapter import apply_alignment, combine, compare_objects, suggest_alignment  # noqa: E402

TAXOS = ROOT / "03-ontology-engine" / "ontologies" / "taxos" / "ontology.yaml"
SQL_OF = {"string": "character varying", "enum": "character varying", "integer": "integer", "decimal": "numeric",
          "float": "double precision", "boolean": "boolean", "date": "date", "datetime": "timestamp with time zone"}


def simulated_export(ref: dict) -> tuple[dict, dict]:
    """세무 정의에서 Auto Ontology 형식 문서를 만든다 (용어 이름은 테이블 이름에서, 링크는 외래키에서)"""
    tables, terms, cid, enums = [], [], {}, {}
    for n, ot in ref["object_types"].items():
        t = ot["source"]["table"]
        cols = []
        for pn, p in ot["properties"].items():
            c = p.get("column") or pn
            cid[(t, c)] = f"{t}.{c}"
            cols.append(col(f"{t}.{c}", c, SQL_OF[p["type"]], nullable=not p.get("required")))
            if p["type"] == "enum":
                enums[(t, c)] = p["values"]
        tables.append({"id": t, "name": t, "pk": [ot["source"]["primary_key"]], "columns": cols})
        terms.append({"id": f"term:{t}", "name": t.rstrip("s").replace("_", " ").title(), "represents": [t]})
    fks = []
    for lt in ref["link_types"].values():
        a, b = ref["object_types"][lt["from"]], ref["object_types"][lt["to"]]
        src, tgt = (a, lt["from_key"]), (b, lt["to_key"])
        if lt["cardinality"] == "one_to_many":
            src, tgt = tgt, src
        fks.append({"source_column_id": cid[(src[0]["source"]["table"], src[1])],
                    "target_column_id": cid[(tgt[0]["source"]["table"], tgt[1])]})
    doc = {"data_layer": {"databases": [{"id": "db", "schemas": [{"id": "s", "name": "public", "tables": tables}]}],
                          "foreign_keys": fks},
           "semantic_layer": {"terms": terms}}
    return doc, enums


def test_taxos_roundtrip_align_combine():
    ref = yaml.safe_load(TAXOS.read_text(encoding="utf-8"))
    doc, enums = simulated_export(ref)
    got = definition(to_minionto(doc, enums))
    before = compare_objects(got, ref)
    assert before["objects"]["found"] == before["objects"]["ref"]
    assert before["links"]["found"] == before["links"]["ref"]
    assert before["properties"]["name_same"] < before["properties"]["found"]     # business_status 등
    align = suggest_alignment(got, ref)
    assert align["properties"]["Customer.status"] == "business_status"
    aligned, log = apply_alignment(got, align, by="A001")
    after = compare_objects(aligned, ref)
    assert after["properties"]["name_same"] == after["properties"]["found"]
    assert after["links"]["end_names_same"] == after["links"]["ref"]
    assert log and all(x["change"] == "rename" for x in log)
    full = combine(aligned, ref)
    rep = validate(Ontology.model_validate(full), base_dir=TAXOS.parent)
    assert rep.ok, [str(i) for i in rep.errors][:5]
