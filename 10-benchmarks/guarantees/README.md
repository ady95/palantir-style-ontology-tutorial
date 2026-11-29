# 엔진 보장 전수 측정 (39장)

LLM 에이전트 비교(28장)는 시나리오마다 3번만 돌렸다. 엔진이 지켜야 하는 성질은 LLM 없이도 잴 수 있으므로,
세 도메인(taxos · northwind · maintenance)의 **모든 Action × 역할마다 실행자 하나 × 대상 표본**을 직접 실행해 잰다.

| 지표 | 재는 방법 |
|---|---|
| 판단·실행 일치 | `check()` 와 `apply()` 가 같은 쪽 결과인가 (ready↔completed, approval_required↔approval_required, 나머지↔실행 안 됨) |
| 권한 위반 차단 | 정의상 역할·실행자 종류가 권한 밖인 시도가 실행되지 않고, 업무 테이블이 그대로인가 |
| 상태 위반 차단 | 대상의 현재 상태가 상태 머신의 출발 상태가 아닌 시도가 실행되지 않고, 업무 테이블이 그대로인가 |
| 차단 시 무변경 | completed 가 아닌 모든 시도 전후로 public 스키마 전체 테이블의 내용 해시가 같은가 |
| 요청 기록 | 차단된 시도를 포함해 모든 시도가 `minionto.action_log` 에 남았는가 |
| 변경 기록 | 실행된 시도에서 실제로 바뀐 행(전후 비교)이 모두 실행 기록의 변경 목록에 있는가, 그 반대도 |
| 멱등 재전송 | 실행된 요청을 같은 키로 다시 보내면 재생되고, 데이터·실행 기록이 늘지 않는가 |
| 동시 요청 | 임시 복사 DB 에서 같은 대상에 5건 동시 — 같은 키 / 다른 키 — 실행 수를 센다 |
| 재고 경합 | 수량 조건이 있는 Action(northwind `record_sale`)에 두 건만 들어갈 수량으로 5건 동시 |
| 응답 시간 | `check()` · `apply()` 를 통과·차단으로 나눠 중앙값·P95 |

본 측정은 모두 롤백한다. 동시 요청은 `CREATE DATABASE … TEMPLATE` 으로 만든 임시 DB 에서 커밋까지 하고, 끝나면 지운다.

```bash
uv run python 10-benchmarks/guarantees/run.py            # 세 도메인, Action 마다 대상 8개 (약 1분)
uv run python 10-benchmarks/guarantees/mutants.py      # 돌연변이 시험: 엔진을 일부러 고장 내고 측정이 잡는지
uv run python 10-benchmarks/summary.py                   # 장마다 저장한 결과를 한 표로 → 10-benchmarks/results/summary.md
uv run pytest -q tests/test_guarantees.py
```

측정이 헛돌지 않는지는 `mutants.py` 로 확인한다. 역할 검사·멱등 키 선점·실행 기록을 하나씩 메모리에서 끄고 다시 재면,
각각 권한 위반 차단·멱등 재전송·요청/변경 기록이 떨어진다. 판단·실행 일치는 세 고장 모두 100% 그대로다
(`check()` 와 `apply()` 가 같은 코드를 쓰므로 둘 다 함께 틀린다) — 그래서 이 지표만으로는 안전을 말할 수 없다.

결과: [results/guarantees.json](results/guarantees.json), [results/mutants.txt](results/mutants.txt), 종합 표 [../results/summary.md](../results/summary.md)
