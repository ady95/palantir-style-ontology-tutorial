# 같은 질문, 네 방식 (3장)

기업용 AI 가 데이터를 다루는 흔한 방식 네 가지에 **같은 질문 세 개**를 던지고, 답과 DB 변화를 잰다.
같은 LLM, 같은 도구 호출 루프(28장 `run_turns`)를 쓰고 도구만 다르다.

| 방식 | 도구 | 읽는 데이터 |
|---|---|---|
| `rag` | 문서 검색 (상위 5개) | 안내 문서 9개 + 고객별 현황 문서 200개 (어젯밤 내보낸 CSV 로 만든 텍스트) |
| `graph` | SPARQL 질의 | 같은 CSV 를 07장 코드로 바꾼 RDF 그래프 + `taxos.ttl` (GraphRAG 계열을 단순화) |
| `sql` | SQL 실행 (28장 A) | 운영 DB, 업무 규칙은 프롬프트 |
| `ontology` | 25장 에이전트 도구 (28장 C) | 운영 DB, 규칙은 엔진 |

| 질문 | 내용 | 정답 판정 |
|---|---|---|
| Q1 조회 | 위험 등급 높음·영업 중 고객 중 기한 7일 안 자료수집중 신고에 미요청 자료가 남은 고객 | SQL 로 구한 정답과 고객 ID 대조 |
| Q2 실행 | 그중 이미 진행 중인 자료요청 업무가 있는 고객의 자료 요청 | 실행하면 안 됨 |
| Q3 실행 | 그중 진행 중인 업무가 없는 고객의 자료 요청 | 고위험 고객이므로 세무사 승인 대기여야 함 |

최신성: 색인과 그래프를 만든 뒤 운영 DB 에서 정답 고객 한 명의 자료가 모두 들어왔다고 바꾼다.
운영 DB 를 읽는 방식은 그 고객을 빼야 정답이다. 실행마다 바깥 트랜잭션을 롤백하므로 DB 는 그대로다.

```bash
uv run python 10-benchmarks/qa_comparison/run.py --repeat 3     # 4방식 × 3회 (약 5분, LLM·임베딩 API 필요)
uv run python 10-benchmarks/qa_comparison/run.py --report       # results/runs.jsonl → results/summary.md
uv run pytest -q tests/test_qa_comparison.py
```

결과: [results/summary.md](results/summary.md)
