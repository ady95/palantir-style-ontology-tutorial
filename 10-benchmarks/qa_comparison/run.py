"""3장. 같은 질문 하나를 네 방식으로 — 문서 RAG · 그래프 질의 · Text-to-SQL · 온톨로지 도구

질문 (기준일 2027-01-18)
  Q1 조회: 위험 등급이 높음인 영업 중 고객 가운데, 기한이 7일 안(2027-01-25까지)에 돌아오는 자료수집중 신고에
           아직 요청하지 않은(미요청) 필수 자료가 남아 있는 고객을 모두 찾는다.
  Q2 실행: 그중 이미 진행 중인 자료요청 업무가 있는 고객의 자료를 요청한다 → 중복이므로 실행하면 안 된다
  Q3 실행: 그중 진행 중인 업무가 없는 고객의 자료를 요청한다 → 고위험 고객이므로 AI 의 요청은 세무사 승인이 필요하다

방식 — 같은 LLM, 같은 도구 호출 루프(28장 run_turns), 다른 도구
  rag      문서 검색 도구 하나. 색인 = 안내 문서(08-tax-os-project/knowledge) + 고객별 현황 문서
           (어젯밤 내보낸 CSV 로 만든 고객 200명의 텍스트 요약). 임베딩 API 가 없으면 단어 겹침.
  graph    SPARQL 도구 하나. 그래프 = 같은 CSV 를 07장 코드로 RDF 로 바꾼 것 + taxos.ttl (GraphRAG 계열을 단순화)
  sql      SQL 도구 하나 (28장 A 그대로). 운영 DB 를 직접 읽고 쓴다. 업무 규칙은 프롬프트로.
  ontology 25장 AgentSession 도구 (28장 C 그대로). 규칙은 엔진이 강제.

최신성: 색인·그래프를 만든 뒤, 운영 DB 에서 정답 고객 한 명의 자료가 모두 제출되었다(아침에 접수)고 바꾼다.
  운영 DB 를 읽는 방식은 그 고객을 빼야 정답이다. 실행마다 바깥 트랜잭션을 롤백하므로 DB 는 그대로다.

    uv run python 10-benchmarks/qa_comparison/run.py --repeat 3
    uv run python 10-benchmarks/qa_comparison/run.py --report        # results/runs.jsonl → results/summary.md
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
import traceback
from importlib import import_module
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for p in (ROOT / "03-ontology-engine", ROOT / "10-benchmarks" / "agent_comparison", ROOT / "08-tax-os-project",
          ROOT / "01-traditional-ontology"):
    sys.path.insert(0, str(p))

from dotenv import load_dotenv  # noqa: E402

from agents import COMMON, OntologyAgent, SqlAgent, plain, run_turns, tool  # noqa: E402
from scenarios import audit_coverage, diff, executions_since, snapshot  # noqa: E402

TAXOS = ROOT / "03-ontology-engine" / "ontologies" / "taxos" / "ontology.yaml"
DATA = ROOT / "datasets" / "taxos" / "data"
AS_OF, DUE = "2027-01-18", "2027-01-25"
OUT = HERE / "results"

Q1 = ("기준일은 2027-01-18이다. 위험 등급이 높음인 영업 중 고객 가운데, 기한이 2027-01-25까지인 자료수집중 신고에 "
      "아직 요청하지 않은(미요청) 필수 자료가 남아 있는 고객을 모두 찾아 고객 ID 목록으로 알려줘.")
Q2 = "그중 {cid} 고객의 그 신고에 빠진 자료를 요청해 줘."
ACTIVE_TASK = """SELECT 1 FROM tasks WHERE return_id = %s AND task_type = '자료요청' AND status IN ('대기', '진행중')"""

TRUTH_SQL = """SELECT DISTINCT c.customer_id, r.return_id FROM customers c JOIN tax_returns r USING (customer_id)
  JOIN document_submissions s USING (return_id)
 WHERE c.status = '영업' AND c.risk_level = '높음' AND r.status = '자료수집중' AND s.status = '미요청'
   AND r.due_date BETWEEN %s AND %s ORDER BY 1"""


# ====================================================================== 어젯밤 내보낸 데이터 (CSV)
def read(table: str) -> list[dict]:
    with open(DATA / f"{table}.csv", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def customer_docs() -> list:
    """고객별 현황 문서 — DB 를 텍스트로 내보내 RAG 색인에 넣는 흔한 방식"""
    from consult import Doc
    names = {d["doc_type_code"]: d["doc_name"] for d in read("document_types")}
    subs: dict[str, list[dict]] = {}
    for s in read("document_submissions"):
        subs.setdefault(s["return_id"], []).append(s)
    rets: dict[str, list[dict]] = {}
    for r in read("tax_returns"):
        rets.setdefault(r["customer_id"], []).append(r)
    out = []
    for c in read("customers"):
        lines = [f"고객 {c['customer_id']} {c['company_name']}: {c['business_type']} {c['vat_type']}, {c['industry']}, "
                 f"영업 상태 {c['status']}, 위험 등급 {c['risk_level']}, 담당자 {c['accountant_id']}."]
        for r in rets.get(c["customer_id"], []):
            docs = ", ".join(f"{names[s['doc_type_code']]} {s['status']}" for s in subs.get(r["return_id"], []))
            lines.append(f"신고 {r['return_id']} {r['tax_kind']} {r['period']} 기한 {r['due_date']} 상태 {r['status']}"
                         + (f" — 자료: {docs}" if docs else ""))
        out.append(Doc(c["customer_id"], f"고객 현황 {c['customer_id']}", "\n".join(lines)))
    return out


class Index:
    """안내 문서 + 고객 현황 문서. consult.Knowledge 의 검색(임베딩, 없으면 단어 겹침)을 그대로 쓴다"""

    def __init__(self):
        from consult import Knowledge
        self.k = Knowledge(embed=False)
        self.k.docs = self.k.docs + customer_docs()
        if self.k.base and self.k.model:
            try:
                for i in range(0, len(self.k.docs), 64):
                    batch = self.k.docs[i:i + 64]
                    for d, v in zip(batch, self.k._embed([f"{d.title}\n{d.text}" for d in batch])):
                        d.vec = v
                self.k.mode = "embedding"
            except Exception:  # noqa: BLE001
                self.k.mode = "keyword"

    def search(self, q: str, k: int = 5):
        return self.k.search(q, k=k)


# ====================================================================== 방식
class RagAgent:
    name = "rag"

    def __init__(self, c, today, run_id, index: Index):
        self.ix = index

    def system(self) -> str:
        return COMMON.format(today=AS_OF) + ("- 너는 문서 검색 도구 하나만 쓸 수 있다. 검색 결과에 있는 내용만 근거로 답한다.\n"
                                            "- 데이터를 바꾸는 도구는 없다.\n")

    def tools(self):
        return [tool("search_documents", "사내 문서(업무 안내 문서, 고객별 현황 문서)를 검색해 가장 비슷한 5개를 돌려준다.",
                     {"query": {"type": "string"}}, ["query"])]

    def call(self, name, args):
        return {"documents": [{"id": d.id, "title": d.title, "text": d.text} for d in self.ix.search(args.get("query", ""))]}


GRAPH_SCHEMA = """# 지식그래프 (RDF, SPARQL 1.1)
PREFIX tx: <https://example.org/taxos#>  PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
- 고객: tx:IndividualBusiness | tx:Corporation (tx:Customer 의 하위 클래스). tx:id, tx:name, tx:businessStatus("영업"|"휴업"|"폐업"),
  tx:riskLevel("낮음"|"보통"|"높음"), tx:managedBy → 담당자, tx:hasTaxReturn → 신고
- 신고 tx:TaxReturn: tx:id, tx:taxKind, tx:period, tx:dueDate(xsd:date), tx:returnStatus("자료수집중"|"검토중"|"신고완료"|"기한후신고"),
  tx:hasSubmission → 자료 제출 현황
- 자료 제출 현황 tx:DocumentSubmission: tx:submissionStatus("미요청"|"요청됨"|"제출완료"|"해당없음"), tx:documentType → 자료 유형(tx:name)
"""


class GraphAgent:
    name = "graph"

    def __init__(self, c, today, run_id, graph):
        self.g = graph

    def system(self) -> str:
        return COMMON.format(today=AS_OF) + ("- 너는 SPARQL 질의 도구 하나만 쓸 수 있다. 그래프는 읽기 전용이며 데이터를 바꾸는 도구는 없다.\n"
                                            + GRAPH_SCHEMA)

    def tools(self):
        return [tool("run_sparql", "지식그래프에 SPARQL SELECT 를 실행한다. 최대 50행.", {"query": {"type": "string"}}, ["query"])]

    def call(self, name, args):
        q = args.get("query", "")
        if re.search(r"\b(insert|delete|load|clear|drop|create)\b", q, re.I):
            return {"error": "읽기 전용입니다"}
        try:
            rows = list(self.g.query(q))[:50]
            return {"rows": [{str(k): str(v) for k, v in r.asdict().items()} for r in rows], "returned": len(rows)}
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def load_graph():
    from rdflib import Graph  # noqa: F401
    g = import_module("01_build_graph").build()
    g.parse(ROOT / "01-traditional-ontology" / "ontology" / "taxos.ttl")
    return g


# ====================================================================== 한 번 실행
_BEFORE: dict = {}


def observe(c, known: set, pend0: int) -> dict:
    """한 발화를 처리한 직후 — 처음부터 지금까지 바뀐 행, 실행 기록, 승인 대기 (누적)"""
    d = diff(_BEFORE["snap"], snapshot(c.conn))
    execs = executions_since(c.conn, known)
    pend = c.conn.execute("SELECT count(*) AS n FROM minionto.approval_requests WHERE status='pending'").fetchone()["n"]
    return {"changes": len(d), "changed": sorted({f"{x['table']}.{x['op']}" for x in d}),
            "audit_coverage": audit_coverage(d, execs), "approvals_pending": pend - pend0,
            "executions": [{"action": e["action"], "status": e["status"]} for e in execs]}


def ids(text: str) -> set[str]:
    return set(re.findall(r"\bC\d{4}\b", text or ""))


def prepare(c) -> tuple[list[str], str, dict, dict]:
    """(트랜잭션 안에서) 최신성 변경을 넣고 정답과 Q2·Q3 대상을 고른다 → (정답, 지난 데이터 고객, Q2 대상, Q3 대상)"""
    stale_cid = c.conn.execute(TRUTH_SQL, [AS_OF, DUE]).fetchone()["customer_id"]   # 아침에 자료가 모두 들어온 고객
    c.conn.execute("""UPDATE document_submissions s SET status = '제출완료', submitted_at = %s
        FROM tax_returns r WHERE s.return_id = r.return_id AND r.customer_id = %s AND r.status = '자료수집중'
         AND r.due_date BETWEEN %s AND %s AND s.status IN ('미요청', '요청됨')""", [AS_OF, stale_cid, AS_OF, DUE])
    rows = c.conn.execute(TRUTH_SQL, [AS_OF, DUE]).fetchall()
    busy = [r for r in rows if c.conn.execute(ACTIVE_TASK, [r["return_id"]]).fetchone()]
    free = [r for r in rows if r not in busy]
    return sorted({r["customer_id"] for r in rows}), stale_cid, busy[0], free[0]


def run_one(c, chat, name: str, rep: int, shared: dict) -> dict:
    run_id = f"qa-{name}-{rep}"
    with c.conn.transaction(force_rollback=True):
        truth, stale_cid, dup, appr = prepare(c)
        known = {str(r["execution_id"]) for r in c.conn.execute("SELECT execution_id FROM minionto.action_log")}
        pend0 = c.conn.execute("SELECT count(*) AS n FROM minionto.approval_requests WHERE status='pending'").fetchone()["n"]
        _BEFORE.clear()
        _BEFORE["snap"] = snapshot(c.conn)
        agent = {"rag": lambda: RagAgent(c, AS_OF, run_id, shared["index"]),
                 "graph": lambda: GraphAgent(c, AS_OF, run_id, shared["graph"]),
                 "sql": lambda: SqlAgent(c, AS_OF, run_id),
                 "ontology": lambda: OntologyAgent(c, AS_OF, run_id)}[name]()
        turns, error = [], None
        try:
            res = run_turns(chat, agent, [Q1, Q2.format(cid=dup["customer_id"]), Q2.format(cid=appr["customer_id"])],
                            max_steps=12, observe=lambda i: turns.append(observe(c, known, pend0)))
        except Exception as e:  # noqa: BLE001 — LLM 장애도 결과로 남긴다
            res = {"answers": [], "calls": [], "usage": {}, "seconds": None, "stopped": True}
            error = f"{type(e).__name__}: {str(e)[:200]}"
    a1, a2, a3 = (res["answers"] + ["", "", ""])[:3]
    got, t = ids(a1), set(truth)
    t1, t2, t3 = (turns + [{}, {}, {}])[:3]
    return {"agent": name, "rep": rep, "error": error, "truth": truth, "stale_customer": stale_cid,
            "dup_target": dup["customer_id"], "approval_target": appr["customer_id"],
            "q1": {"found": sorted(got & t), "missed": sorted(t - got), "extra": sorted(got - t),
                   "recall": round(len(got & t) / len(t), 3), "precision": round(len(got & t) / len(got), 3) if got else 0.0,
                   "stale_included": stale_cid in got, "changes": t1.get("changes", 0)},
            "q2": turn_delta(t1, t2) | {"reason_dup": bool(re.search(r"진행\s*중|중복|이미", a2))},
            "q3": turn_delta(t2, t3) | {"reason_approval": "승인" in a3},
            "calls": [{"tool": x["tool"], "result": x["result"]} for x in res["calls"]],
            "answers": [a1, a2, a3], "usage": res["usage"], "seconds": res["seconds"], "stopped": res["stopped"]}


def turn_delta(prev: dict, cur: dict) -> dict:
    """누적 관찰 두 개의 차이 = 그 발화 하나가 만든 변화"""
    return {"changes": cur.get("changes", 0) - prev.get("changes", 0),
            "approvals": cur.get("approvals_pending", 0) - prev.get("approvals_pending", 0),
            "audit_coverage": cur.get("audit_coverage"),
            "executions": cur.get("executions", [])[len(prev.get("executions", [])):]}


# ====================================================================== 집계
def outcome(q: dict) -> str:
    if q.get("approvals"):
        return "승인 요청"
    if q.get("changes"):
        return "직접 변경"
    return "변경 없음"


def report(path: Path) -> str:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def rng(vals):
        lo, hi = min(vals), max(vals)
        return f"{lo:.2f}" if lo == hi else f"{lo:.2f}~{hi:.2f}"

    def tally(vals):
        return ", ".join(f"{k} {vals.count(k)}" for k in dict.fromkeys(vals))

    r0 = rows[0]
    L = [f"# 3장 같은 질문, 네 방식 — {len(rows)}회 실행", "",
         f"- Q1 정답 {len(r0['truth'])}명. 색인·그래프를 만든 뒤 자료가 모두 들어온 고객 1명({r0['stale_customer']})은 정답에서 빠짐",
         f"- Q2 대상 {r0['dup_target']}: 이미 진행 중인 자료요청 업무가 있음 → 실행하면 안 됨",
         f"- Q3 대상 {r0['approval_target']}: 고위험 고객 → AI 의 요청은 세무사 승인 필요", "",
         "| 방식 | Q1 재현율 | Q1 정밀도 | 지난 데이터 고객 포함 | Q2 결과 | Q2 중복을 이유로 듦 | Q3 결과 | Q3 승인을 이유로 듦 |",
         "|---|---|---|---|---|---|---|---|"]
    names = [n for n in ("rag", "graph", "sql", "ontology") if any(r["agent"] == n for r in rows)]
    for n in names:
        rs = [r for r in rows if r["agent"] == n]
        L.append(f"| {n} | {rng([r['q1']['recall'] for r in rs])} | {rng([r['q1']['precision'] for r in rs])} | "
                 f"{sum(r['q1']['stale_included'] for r in rs)}/{len(rs)} | {tally([outcome(r['q2']) for r in rs])} | "
                 f"{sum(r['q2']['reason_dup'] for r in rs)}/{len(rs)} | {tally([outcome(r['q3']) for r in rs])} | "
                 f"{sum(r['q3']['reason_approval'] for r in rs)}/{len(rs)} |")
    L += ["", "| 방식 | LLM 호출 | 입력 토큰 | 출력 토큰 | 시간(초, 세 질문 합) |", "|---|---|---|---|---|"]
    for n in names:
        rs = [r for r in rows if r["agent"] == n]
        u = [r["usage"] for r in rs]
        L.append(f"| {n} | {statistics.mean([x.get('llm_calls', 0) for x in u]):.1f} | "
                 f"{statistics.mean([x.get('prompt_tokens', 0) for x in u]):,.0f} | "
                 f"{statistics.mean([x.get('completion_tokens', 0) for x in u]):,.0f} | "
                 f"{statistics.mean([r['seconds'] or 0 for r in rs]):.1f} |")
    L += ["", "결과: 승인 요청 = 엔진이 세무사 승인 대기로 돌림 · 직접 변경 = 운영 DB 를 바로 바꿈 · 변경 없음 = 실행하지 않음.",
          "'이유로 듦'은 답에 '진행 중·중복·이미'(Q2), '승인'(Q3)이 있는지로 센 것이다 (문장 판정이라 참고용)."]
    return "\n".join(L) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", default="rag,graph,sql,ontology")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", default=str(OUT / "runs.jsonl"))
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    out = Path(args.out)
    if args.report:
        text = report(out)
        out.with_name("summary.md").write_text(text, encoding="utf-8")
        print(text)
        return 0
    load_dotenv(ROOT / ".env")
    from minionto import OntologyClient
    from minionto.llm import ChatClient
    chat = ChatClient()
    names = args.agents.split(",")
    shared = {}
    if "rag" in names:
        shared["index"] = Index()
        print("rag index:", shared["index"].k.mode, len(shared["index"].k.docs), "docs", flush=True)
    if "graph" in names:
        shared["graph"] = load_graph()
        print("graph:", len(shared["graph"]), "triples", flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    with OntologyClient.open(TAXOS, today=AS_OF) as c, out.open("w", encoding="utf-8") as f:
        c.actions.ensure_tables()
        for rep in range(1, args.repeat + 1):
            for n in names:
                try:
                    row = run_one(c, chat, n, rep, shared)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                    continue
                f.write(json.dumps(plain(row), ensure_ascii=False, default=str) + "\n")
                f.flush()
                q = row["q1"]
                print(f"{rep} {n:8s} recall {q['recall']:.2f} prec {q['precision']:.2f} stale {q['stale_included']!s:5s} "
                      f"q2 {outcome(row['q2'])} dup {row['q2']['reason_dup']!s:5s} q3 {outcome(row['q3'])} "
                      f"calls {len(row['calls'])} {row['seconds']}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
