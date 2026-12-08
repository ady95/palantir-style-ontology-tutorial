"""38장. DB 에서 운영형 온톨로지까지 — Auto Ontology 의미 모델 → MiniOnto (LLM 불필요)

    uv run python 09-auto-ontology/38_mapping.py --suggest     # 이름 맞춤안을 review/mapping_suggested.yaml 로 낸다
    uv run python 09-auto-ontology/38_mapping.py               # results38/ao_model.yaml + review/mapping_review.yaml

준비: Auto Ontology 로 세무 DB 를 컴파일한 뒤 모델을 기본 형식으로 내보내 results38/ao_model.yaml 로 둔다
      (화면의 Settings → Import / Export, 또는 POST /api/model/export {"format": "auto_ontology"}).

1. 의미 모델    Auto Ontology 가 만든 테이블·용어·외래키·지표 SQL
2. 변환         어댑터로 Object Type·Link Type 을 만든다. enum 값은 DB 의 CHECK 제약에서 보강한다
3. 비교         손으로 쓴 세무 정의(v0.8.0)와 테이블·컬럼·키 쌍으로 맞대어 본다
4. 결합 시도    운영 계층(Action·권한·보안·상태 머신)을 그대로 붙이면 무엇이 깨지는가
5. 이름 맞춤    전문가가 확정한 이름 맞춤(review/mapping_review.yaml)을 적용한다. 바뀐 것은 수정 기록으로 남는다
6. 관문         검증기 · DB 대조 · 판단 비교(세무 정의와 같은 대상·같은 실행자에서 check() 결과가 같은가)
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections import Counter
from pathlib import Path

import psycopg
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from ao_adapter import (Catalog, apply_alignment, check_enums, combine, compare_objects, definition,  # noqa: E402
                        load_model, primary_keys, suggest_alignment, to_minionto)
from extract import TAXOS  # noqa: E402

from minionto import OntologyClient  # noqa: E402
from minionto.db import check_database, database_url  # noqa: E402
from minionto.metamodel import Ontology  # noqa: E402
from minionto.validator import validate  # noqa: E402

ev = importlib.import_module("36_extract")
TODAY = ev.TODAY


def section(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def show_compare(c: dict, limit: int = 12) -> None:
    o, p, lk = c["objects"], c["properties"], c["links"]
    print(f"  객체   {o['found']}/{o['ref']} (같은 이름 {o['name_same']}, 같은 기본 키 {o['pk_same']})"
          + (f" · 정의에 없는 객체 {o['extra']}" if o["extra"] else "")
          + (f" · 변환에 없는 객체 {o['missing']}" if o["missing"] else ""))
    print(f"  속성   {p.get('found', 0)}/{p.get('ref', 0)} (같은 이름 {p.get('name_same', 0)}, 같은 타입 "
          f"{p.get('type_same', 0)}, 같은 필수 여부 {p.get('required_same', 0)}, enum 값 일치 "
          f"{p.get('enum_same', 0)}/{p.get('enum_ref', 0)})")
    print(f"  링크   {lk.get('found', 0)}/{lk.get('ref', 0)} (같은 끝 이름 {lk.get('end_names_same', 0)})")
    for d in c["diffs"][:limit]:
        print(f"    - {d}")
    if len(c["diffs"]) > limit:
        print(f"    … 외 {len(c['diffs']) - limit}건")


def judge_all(taxos: OntologyClient, data: dict) -> dict:
    """세무 정의의 Action 마다 같은 대상·같은 실행자로 check() 를 돌려 결과를 비교한다 (항상 롤백)"""
    rows = {}
    with taxos.conn.transaction(force_rollback=True):
        taxos.actions.ensure_tables()
        c = OntologyClient(Ontology.model_validate(data), base_dir=TAXOS.parent, today=TODAY)
        c._conn = taxos.conn
        for name, act in taxos.onto.actions.items():
            if taxos.objects(act.target).first() is None:      # 대상 객체가 아직 없는 Action 은 잴 표본이 없다
                rows[name] = {"comparable": False, "empty": True}
                continue
            rows[name] = ev.behaviour(taxos, c, name, name)
    comp = [r for r in rows.values() if r.get("comparable")]
    same, total = sum(r["same"] for r in comp), sum(r["total"] for r in comp)
    eff_t = sum(r["effects"]["tried"] for r in comp)
    eff_s = sum(r["effects"]["same"] for r in comp)
    return {"actions": f"{len(comp)}/{len(rows)}", "judge": f"{same}/{total}",
            "rate": round(same / total, 3) if total else 0, "effects": f"{eff_s}/{eff_t}",
            "empty": [n for n, r in rows.items() if r.get("empty")],
            "differ": [n for n, r in rows.items() if r.get("comparable") and r["same"] != r["total"]]}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="results38/ao_model.yaml")
    ap.add_argument("--review", default="review/mapping_review.yaml")
    ap.add_argument("--suggest", action="store_true", help="이름 맞춤안만 만들고 끝낸다")
    args = ap.parse_args()
    out = HERE / "results38"
    out.mkdir(exist_ok=True)
    ref = yaml.safe_load(TAXOS.read_text(encoding="utf-8"))
    doc = load_model(HERE / args.model)

    section(f"1. Auto Ontology 의미 모델 — {args.model}")
    cat = Catalog(doc)
    fk = Counter(o for *_, o in cat.foreign_keys)
    print(f"  테이블 {len(cat.tables)} · 컬럼 {len(cat.columns)} · 용어 {len(cat.terms)} · "
          f"외래키 선언 {fk['declared']} (의미 외래키로 다시 확인 {cat.confirmed}) / 추론만 {fk['semantic']} · "
          f"지표 SQL {len(cat.sql_attributes)} · 기본 키가 있는 테이블 "
          f"{sum(1 for t in cat.tables.values() if t.get('pk'))}")
    for t in cat.terms:
        reps = ", ".join(cat.tables[r]["name"] for r in t.get("represents", []) if r in cat.tables)
        print(f"    {t.get('name', ''):28} → {reps or '-'}")

    section("2. 변환 — 어댑터 (enum·기본 키는 DB 제약으로 보강)")
    url = database_url(Ontology.model_validate(ref))
    with psycopg.connect(url, connect_timeout=5) as conn:
        enums, pks = check_enums(conn), primary_keys(conn)
    m = to_minionto(doc, enums, pks)
    print(f"  {m.summary()} · CHECK 에서 읽은 enum {len(enums)}개 · 기본 키 제약 {len(pks)}개")
    for n in m.notes:
        print(f"    {n}")
    got = definition(m)
    rep = validate(Ontology.model_validate(got))
    print(f"  검증기 (객체 모델만): 오류 {len(rep.errors)}")
    (out / "mapped.yaml").write_text(yaml.safe_dump(got, allow_unicode=True, sort_keys=False), encoding="utf-8")

    section("3. 손으로 쓴 세무 정의와 비교 — 이름 맞춤 전")
    before = compare_objects(got, ref)
    show_compare(before)
    align = suggest_alignment(got, ref)
    if args.suggest:
        path = HERE / "review" / "mapping_suggested.yaml"
        path.write_text(yaml.safe_dump(align, allow_unicode=True, sort_keys=False), encoding="utf-8")
        print(f"\n  이름 맞춤안 → {path.relative_to(HERE)} "
              f"(객체 {len(align['objects'])}, 속성 {len(align['properties'])}, 링크 {len(align['links'])})")
        return 0

    section("4. 운영 계층을 그대로 붙이면")
    raw = combine(got, ref)
    rep = validate(Ontology.model_validate(raw), base_dir=TAXOS.parent)
    print(f"  검증기 오류 {len(rep.errors)}")
    for i in rep.errors[:10]:
        print(f"    {i}")

    section(f"5. 이름 맞춤 — {args.review}")
    review = yaml.safe_load((HERE / args.review).read_text(encoding="utf-8"))
    aligned, log = apply_alignment(got, review, by=review["reviewer"]["id"], reason=review.get("reason", ""))
    print(f"  검토자 {review['reviewer']['id']} · 수정 기록 {len(log)}건 "
          f"{dict(Counter(x['target'].split(':')[0] for x in log))}")
    unconfirmed = {k: len(set(align[k]) - set(review.get(k) or {})) for k in ("objects", "properties", "links")}
    print(f"  맞춤안 중 채택하지 않은 항목 {unconfirmed}")
    (out / "mapping_log.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    show_compare(compare_objects(aligned, ref))

    section("6. 관문 — 결합한 정의")
    full = combine(aligned, ref)
    onto = Ontology.model_validate(full)
    rep = validate(onto, base_dir=TAXOS.parent)
    print(f"  검증기       오류 {len(rep.errors)}, 경고 {len(rep.warnings)}")
    for i in rep.errors[:10]:
        print(f"    {i}")
    db = check_database(onto, url)
    print(f"  DB 대조      오류 {len(db.errors)}")
    (out / "combined.yaml").write_text(yaml.safe_dump(full, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if rep.ok and db.ok:
        taxos = OntologyClient.open(TAXOS, today=TODAY)
        j = judge_all(taxos, full)
        taxos.close()
        print(f"  판단 비교    Action {j['actions']} · 판단 일치 {j['judge']} ({j['rate']:.1%}) · 변경 일치 {j['effects']}")
        if j["empty"]:
            print(f"    대상 객체가 없어 재지 않은 Action: {', '.join(j['empty'])}")
        if j["differ"]:
            print(f"    다른 Action: {', '.join(j['differ'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
