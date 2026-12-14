# palantir-style-ontology-tutorial

위키독스 도서 **「팔란티어식 온톨로지 따라하기」** 의 예제 코드 저장소입니다.

<p align="center">
  <img src="cover/book-cover.png" alt="팔란티어식 온톨로지 따라하기 책표지" width="300">
</p>

> 전통적인 온톨로지에서 AI 에이전트까지, 오픈소스로 구현하는 기업용 지식·의사결정·업무 실행 시스템

### 책 구매

- YES24: 준비중
- 교보문고: 준비중
- 위키독스: https://wikidocs.net/book/22337

## 소개

팔란티어 제품 사용법이 아니라, 팔란티어식 온톨로지의 설계 사상(Object·Link·Function·Action·Security·Write-back)을
PostgreSQL + Python 기반 오픈소스로 직접 구현하고 AI 에이전트와 결합하는 실습 코드를 제공합니다.

> 이 저장소는 팔란티어 제품의 내부 구현을 복제하거나 묘사하지 않습니다. 핵심 설계 개념을 재현하는 교육·연구용 PoC입니다.

## 저장소 구성

| 디렉터리 | 내용 | 장 |
|---|---|---|
| `01-traditional-ontology/` | RDF·OWL·SPARQL·SHACL 실습 | PART 2 (5~8장) |
| `03-ontology-engine/examples/` | 장별 실행 예제 (`17_*.py` ~ `27_*.py`) | 17~27장 |
| `03-ontology-engine/ontologies/` | 도메인 정의 (taxos · northwind · maintenance) | 16장~ |
| `06-hybrid-ontology/` | Semantic + Operational 하이브리드 (매핑, 추론과 업무 규칙 결합, 고객 분류 반영 `segments.py`) | 29~30장 |
| `07-northwind-project/` | Northwind 기반 주문·재고 관리 (발주 업무) | 32장 |
| `08-tax-os-project/` | 세무 업무 자동화 (합성 데이터, 업무 규칙 목록, 상담·신고), 신고 지연 위험 업무 그래프 `workflow.py`(27장) | 27·33~34장 |
| `09-auto-ontology/` | Operational Ontology 자동 생성 (업무 문서에서 규칙·Action 추출, Q/A 기반 생성과 전문가 검증·등록 관문) | 36~37장 |
| `10-benchmarks/` | PoC·비교 실험 — 같은 질문 네 방식(RAG·그래프·SQL·온톨로지) `qa_comparison/`, 에이전트 비교 `agent_comparison/`, 방식별 비교 `approach_comparison/`, 재사용성 `reuse/`, 엔진 보장 전수 측정 `guarantees/`, 결과 종합 `summary.py` | 3·28·31·35·39장 |
| `datasets/` | 공개·합성 실습 데이터 | |
| `tests/` | 통합 테스트 | |

범용 엔진 MiniOnto(메타모델·YAML DSL·검증기·Object/Link·Function/Action Engine·Registry/API/SDK·상태 머신·인증·권한 정책·승인·멱등성·Outbox·감사 로그·에이전트 인터페이스·MCP 서버)는 따로 배포하는 [minionto](https://github.com/ady95/minionto) 패키지입니다. `uv sync` 가 `pyproject.toml` 에 적힌 태그로 설치합니다. 권한·승인·감사(PART 5)와 MCP 연동(PART 6)은 별도 디렉터리가 아니라 패키지의 모듈로 들어 있습니다.

장마다 태그(`ch20` … `ch39.1`)가 있어 그 장을 쓸 때의 코드로 돌아갈 수 있습니다. 태그 `pre-package` 까지는 엔진을 패키지가 아니라 `03-ontology-engine/minionto/` 폴더에 담고 있습니다.

## 실습 환경

- Python 3.11+ (권장: [uv](https://docs.astral.sh/uv/))
- Docker / Docker Compose (PostgreSQL 17 + pgvector)
- LLM: OpenAI 호환 API (상용 API 또는 로컬 LLM 서버)
- 임베딩: 임베딩 API (예: bge-m3)

```bash
cp .env.example .env        # API 주소·모델·DB 포트 설정
docker compose up -d        # PostgreSQL 기동 (최초 1회 Northwind·세무 합성 데이터 자동 적재)
bash scripts/check_db.sh    # Northwind 적재 확인
bash scripts/load_taxos.sh  # 세무 합성 데이터 (재)적재 + 행 수 확인
bash scripts/load_maintenance.sh  # 설비 정비 합성 데이터 (35장, 이미 띄운 컨테이너에)
```

| 데이터베이스 | 용도 |
|---|---|
| `ontology` | Ontology Registry 정의 버전 (엔진의 실행 기록·감사 로그는 각 업무 DB의 `minionto` 스키마) |
| `northwind` | Northwind 샘플 데이터 ([datasets/northwind](datasets/northwind/)) |
| `taxos` | 세무 사무소 합성 데이터 ([datasets/taxos](datasets/taxos/)) |
| `maintenance` | 설비 정비 합성 데이터, 35장 ([datasets/maintenance](datasets/maintenance/)) |

기본 포트는 `5434`입니다. 이미 사용 중이면 `.env`의 `POSTGRES_PORT`를 바꾸세요.

## 데이터 안내

공개 예제는 공개 샘플 DB(Northwind) 또는 합성 데이터만 사용합니다. 실제 고객 데이터는 포함하지 않습니다.
