"""38장. NVIDIA Auto Ontology 의 의미 모델 → MiniOnto 객체 모델 매핑 어댑터

입력은 Auto Ontology 의 모델 내보내기 YAML(기본 형식, POST /api/model/export)이다.

    data_layer:      databases → schemas → tables → columns (pk, 타입, null 여부, 표본 값, is_unique)
                     foreign_keys (선언된 외래키), joins
    semantic_layer:  terms (이름·설명·represents=테이블·columns_attributes=컬럼 의미)
                     semantic_fks (참조되는 키의 column attribute ← 참조하는 column. 선언 외래키도 여기 다시 나온다)
                     sql_attributes (지표 SQL)

변환 규칙
    term 하나              → Object Type 하나 (represents 의 첫 테이블)
    테이블 컬럼             → Property (SQL 타입 → MiniOnto 타입, NOT NULL → required)
    column attribute       → Property 의 display_name·description
    외래키·semantic fk      → Link Type (외래키를 가진 쪽 → 참조 대상, many_to_one)
    sql attribute          → Function 후보 (구현이 없으므로 정의에 넣지 않고 목록으로만 낸다)
    CHECK (... IN (...))   → enum 값 (Auto Ontology 결과에는 없다. DB 에서 직접 읽어 보강한다)
    기본 키                → 내보내기의 pk. 비어 있으면 DB 의 기본 키 제약에서 보강한다
                             (읽기 전용 역할로 연결하면 Auto Ontology 의 pk 가 비어 나온다 — 38-3)

Auto Ontology 가 주지 않는 것 — 상태 머신, Action, 권한, 보안 정책 — 은 이 어댑터가 만들지 않는다.
그것은 36·37장의 문서 기반 생성과 전문가 검토가 채운다.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# Postgres 타입 → MiniOnto 속성 타입
SQL_TYPES = [
    (r"^(character varying|varchar|character|char|text|uuid|citext)", "string"),
    (r"^(smallint|integer|int|int2|int4|int8|bigint|serial|bigserial)", "integer"),
    (r"^(numeric|decimal|money)", "decimal"),
    (r"^(real|double precision|float)", "float"),
    (r"^bool", "boolean"),
    (r"^date$", "date"),
    (r"^timestamp", "datetime"),
    (r"^bytea", "binary"),
]


def prop_type(sql_type: str) -> str | None:
    t = (sql_type or "").strip().lower()
    for pat, mt in SQL_TYPES:
        if re.match(pat, t):
            return mt
    return None


def pascal(name: str) -> str:
    """'Tax Return' / 'tax_returns' → 'TaxReturn' (끝의 복수 s 는 테이블 이름일 때만 뗀다)"""
    parts = [p for p in re.split(r"[^0-9A-Za-z]+", name) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or name


def snake(name: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return re.sub(r"[^0-9A-Za-z]+", "_", s).strip("_").lower()


def singular(word: str) -> str:
    for a, b in (("ies", "y"), ("sses", "ss"), ("ses", "s"), ("s", "")):
        if word.endswith(a) and len(word) > len(a) + 1:
            return word[: -len(a)] + b
    return word


def plural(word: str) -> str:
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    return word + "s"


@dataclass
class Note:
    """변환 중 사람이 봐야 할 것 — 어댑터가 정하지 못했거나 버린 것"""
    kind: str       # term·property·link·function·enum
    where: str
    message: str

    def __str__(self) -> str:
        return f"[{self.kind}] {self.where}: {self.message}"


@dataclass
class Mapping:
    """어댑터 결과: MiniOnto 정의 조각(object_types·link_types) + 추적 정보"""
    object_types: dict[str, dict] = field(default_factory=dict)
    link_types: dict[str, dict] = field(default_factory=dict)
    functions: list[dict] = field(default_factory=list)      # sql attribute → Function 후보
    lineage: dict[str, dict] = field(default_factory=dict)   # Object Type → term·table id
    notes: list[Note] = field(default_factory=list)

    def note(self, kind: str, where: str, message: str) -> None:
        self.notes.append(Note(kind, where, message))

    def summary(self) -> dict:
        return {"object_types": len(self.object_types),
                "properties": sum(len(o["properties"]) for o in self.object_types.values()),
                "link_types": len(self.link_types), "function_candidates": len(self.functions),
                "notes": dict(Counter(n.kind for n in self.notes))}


def load_model(path: str | Path) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


class Catalog:
    """내보내기 YAML 의 id 참조를 풀어 주는 색인"""

    def __init__(self, doc: dict):
        self.tables: dict[str, dict] = {}
        self.columns: dict[str, tuple[dict, dict]] = {}       # column id → (table, column)
        for db in doc.get("data_layer", {}).get("databases", []):
            for sch in db.get("schemas", []):
                for t in sch.get("tables", []):
                    self.tables[t["id"]] = {**t, "schema": sch.get("name", "")}
                    for c in t.get("columns", []):
                        self.columns[c["id"]] = (self.tables[t["id"]], c)
        sem = doc.get("semantic_layer", {})
        self.terms: list[dict] = sem.get("terms", [])
        self.attr_column: dict[str, str] = {a["id"]: a.get("column_id", "")
                                            for t in self.terms for a in t.get("columns_attributes", [])}
        self.foreign_keys = [(fk["source_column_id"], fk["target_column_id"], "declared")
                             for fk in doc.get("data_layer", {}).get("foreign_keys", [])]
        declared = {(s, t) for s, t, _ in self.foreign_keys}
        self.confirmed = 0          # 선언 외래키를 의미 외래키로 다시 확인한 수
        for s in sem.get("semantic_fks", []):
            # semantic fk: column_id(참조하는 컬럼) → column_attribute_id 가 가리키는 컬럼(참조되는 키)
            tgt = self.attr_column.get(s.get("column_attribute_id", ""), "")
            src = s.get("column_id", "")
            if not (src and tgt):
                continue
            if (src, tgt) in declared:
                self.confirmed += 1
            else:
                self.foreign_keys.append((src, tgt, "semantic"))
        sql = sem.get("sql_attributes", {}) or {}
        self.sql_attributes = [(src, a) for src in ("manual", "table", "sql", "bridge_table")
                               for a in sql.get(src, []) or []]

    def column(self, cid: str) -> tuple[dict, dict] | None:
        return self.columns.get(cid)


def _title_property(table: dict, props: dict[str, dict], pk: str) -> str:
    for c in table.get("columns", []):
        n = c["name"].lower()
        if props.get(c["name"], {}).get("type") == "string" and (n.endswith("name") or n in ("title", "period")):
            return c["name"]
    return pk


def to_minionto(doc: dict, enums: dict[tuple[str, str], list[str]] | None = None,
                pks: dict[str, list[str]] | None = None) -> Mapping:
    """Auto Ontology 모델 문서 → Mapping. enums 는 (테이블, 컬럼) → 허용 값 (DB 의 CHECK 제약에서 읽은 것),
    pks 는 테이블 → 기본 키 컬럼 (내보내기의 pk 가 비었을 때만 쓴다)"""
    cat = Catalog(doc)
    enums = enums or {}
    pks = pks or {}
    m = Mapping()
    by_table: dict[str, str] = {}          # table id → Object Type 이름

    for term in cat.terms:
        reps = [r for r in term.get("represents", []) if r in cat.tables]
        if not reps:
            m.note("term", term.get("name", term["id"]), "테이블에 연결되지 않은 용어 — 객체로 만들지 않음")
            continue
        if len(reps) > 1:
            m.note("term", term["name"], f"테이블 {len(reps)}개를 대표 — 첫 테이블만 객체로 만듦 "
                                         f"({', '.join(cat.tables[r]['name'] for r in reps)})")
        table = cat.tables[reps[0]]
        if reps[0] in by_table:
            m.note("term", term["name"], f"테이블 {table['name']} 은 이미 {by_table[reps[0]]} 로 만들어짐 — 건너뜀")
            continue
        name = pascal(term.get("name") or singular(table["name"]))
        if name in m.object_types:
            name = pascal(singular(table["name"]))
        pk = table.get("pk") or []
        if not pk and pks.get(table["name"]):
            pk = pks[table["name"]]
            m.note("pk", name, f"내보내기에 기본 키가 없어 DB 제약에서 보강 ({', '.join(pk)})")
        if len(pk) != 1:
            m.note("term", name, f"기본 키가 {len(pk)}개 — MiniOnto 는 단일 키만 받음, 사람이 정해야 함")
        attrs = {cat.attr_column.get(a["id"]): a for a in term.get("columns_attributes", [])}
        props: dict[str, dict] = {}
        for c in table.get("columns", []):
            t = prop_type(c.get("type", ""))
            if t is None:
                m.note("property", f"{name}.{c['name']}", f"알 수 없는 SQL 타입 '{c.get('type')}' — 건너뜀")
                continue
            p: dict[str, Any] = {"type": t}
            vals = enums.get((table["name"], c["name"]))
            if vals and t == "string":
                p = {"type": "enum", "values": list(vals)}
            elif t == "string" and _looks_enum(c):
                m.note("enum", f"{name}.{c['name']}",
                       f"표본 값이 몇 가지뿐 ({', '.join(map(str, c['sample_values'][:6]))}) — "
                       "enum 후보지만 표본만으로는 허용 값 전체를 알 수 없음")
            if not c.get("is_nullable", True) or c["name"] in pk:
                p["required"] = True
            a = attrs.get(c["id"])
            if a and a.get("name") and snake(a["name"]) != c["name"]:
                p["display_name"] = a["name"]
            desc = (a or {}).get("description") or c.get("description")
            if desc:
                p["description"] = desc
            props[c["name"]] = p
        ot: dict[str, Any] = {"display_name": term.get("name") or name}
        if term.get("description"):
            ot["description"] = term["description"]
        ot["source"] = {"table": table["name"], "primary_key": pk[0] if pk else ""}
        ot["title_property"] = _title_property(table, props, pk[0] if pk else "")
        ot["properties"] = props
        m.object_types[name] = ot
        by_table[reps[0]] = name
        m.lineage[name] = {"term": term["id"], "table": table["id"], "table_name": table["name"]}

    seen: set[tuple[str, str]] = set()
    for src_id, tgt_id, origin in cat.foreign_keys:
        s, t = cat.column(src_id), cat.column(tgt_id)
        if not s or not t:
            m.note("link", f"{src_id}→{tgt_id}", "모르는 컬럼을 가리키는 외래키 — 건너뜀")
            continue
        (st, sc), (tt, tc) = s, t
        fo, to = by_table.get(st["id"]), by_table.get(tt["id"])
        if not fo or not to:
            m.note("link", f"{st['name']}.{sc['name']}→{tt['name']}.{tc['name']}",
                   "한쪽 테이블이 객체가 아님 — 링크를 만들지 않음")
            continue
        key = (f"{st['name']}.{sc['name']}", f"{tt['name']}.{tc['name']}")
        if key in seen:
            continue
        seen.add(key)
        fwd = sc["name"][:-3] if sc["name"].endswith("_id") and len(sc["name"]) > 3 else snake(to)
        rev = plural(snake(fo))
        lname = f"{snake(fo)}_{fwd}"
        m.link_types[lname] = {"from": fo, "to": to, "cardinality": "many_to_one",
                               "from_key": sc["name"], "to_key": tc["name"],
                               "forward_name": fwd, "reverse_name": rev}
        if origin == "semantic":
            m.note("link", lname, "DB 에 선언되지 않은 외래키 — Auto Ontology 가 데이터로 확인해 추론한 링크")

    # 링크 이름 충돌(같은 객체에서 같은 이름) 표시 — 사람이 이름을 정해야 한다
    names: Counter = Counter()
    for lt in m.link_types.values():
        names[(lt["from"], lt["forward_name"])] += 1
        names[(lt["to"], lt["reverse_name"])] += 1
    for (ot, n), k in names.items():
        if k > 1:
            m.note("link", f"{ot}.{n}", f"같은 이름의 링크 끝이 {k}개 — 이름을 바꿔야 함")

    for origin, a in cat.sql_attributes:
        owner = next((n for n, lin in m.lineage.items() if lin["term"] == a.get("term_id")), None)
        m.functions.append({"name": snake(a.get("name") or a["id"]), "object_type": owner, "origin": origin,
                            "description": a.get("description", ""), "sql": a.get("sql", "")})
    if m.functions:
        m.note("function", "sql_attributes", f"지표 SQL {len(m.functions)}개 — Function 후보 (구현은 사람이 결정)")
    return m


SAMPLE_CAP = 5   # 내보내기의 sample_values 는 컬럼당 최대 5개 (086b25e 실측)


def _looks_enum(c: dict) -> bool:
    """표본이 상한보다 적은 서로 다른 값으로 끝났고, 고유 컬럼이 아니면 enum 후보"""
    if c.get("is_unique"):
        return False
    distinct = len(set(map(str, c.get("sample_values") or [])))
    return 1 < distinct < SAMPLE_CAP


def check_enums(conn) -> dict[tuple[str, str], list[str]]:
    """public 스키마의 CHECK (col IN ('a', 'b')) 제약에서 enum 허용 값을 읽는다 (Postgres)"""
    rows = conn.execute("""
        SELECT rel.relname, pg_get_constraintdef(con.oid)
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        JOIN pg_namespace ns ON ns.oid = rel.relnamespace
        WHERE con.contype = 'c' AND ns.nspname = 'public'
    """).fetchall()
    out: dict[tuple[str, str], list[str]] = {}
    for table, expr in rows:
        # Postgres 는 IN (...) 을 '(col)::text = ANY ((ARRAY[...])::text[])' 로 돌려준다
        mcol = re.match(r"CHECK \(\(+\(?(\w+)\)?(?:::\w+(?: \w+)?)? = ANY \(\(?ARRAY\[(.*?)\]", expr)
        if not mcol:
            continue
        vals = re.findall(r"'((?:[^']|'')*)'", mcol.group(2))
        if vals:
            out[(table, mcol.group(1))] = [v.replace("''", "'") for v in vals]
    return out


def primary_keys(conn) -> dict[str, list[str]]:
    """public 스키마의 기본 키 제약 (Postgres). pg_constraint 는 SELECT 권한만 있는 역할에도 보인다"""
    rows = conn.execute("""
        SELECT rel.relname, att.attname
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        JOIN pg_namespace ns ON ns.oid = rel.relnamespace
        JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
        JOIN pg_attribute att ON att.attrelid = rel.oid AND att.attnum = k.attnum
        WHERE con.contype = 'p' AND ns.nspname = 'public'
        ORDER BY rel.relname, k.ord
    """).fetchall()
    out: dict[str, list[str]] = {}
    for table, column in rows:
        out.setdefault(table, []).append(column)
    return out


def definition(m: Mapping, name: str = "auto", version: str = "0.1.0", url_env: str = "TAXOS_DATABASE_URL") -> dict:
    """Mapping → MiniOnto 정의 (객체 모델만, Action 없음)"""
    return {"ontology": {"name": name, "version": version, "display_name": f"{name} (Auto Ontology 변환)"},
            "datasource": {"url_env": url_env},
            "object_types": m.object_types, "link_types": m.link_types, "actions": {}}


# ---------------------------------------------------------------------------
# 운영 정의와 비교·이름 맞춤·결합
# ---------------------------------------------------------------------------
OPERATIONAL_KEYS = ("roles", "security", "subscriptions", "interfaces", "functions", "actions")
OBJECT_OPERATIONAL = ("state_machine", "implements")


def _col(pname: str, p: dict) -> str:
    return p.get("column") or pname


def _link_key(data: dict, lt: dict) -> frozenset:
    ots = data["object_types"]
    return frozenset({f"{ots[lt['from']]['source']['table']}.{lt['from_key']}",
                      f"{ots[lt['to']]['source']['table']}.{lt['to_key']}"})


def _link_ends(lt: dict) -> dict[str, str]:
    """객체 타입 → 그 객체에서 부르는 링크 끝 이름"""
    return {lt["from"]: lt["forward_name"], lt["to"]: lt["reverse_name"]}


def compare_objects(got: dict, ref: dict) -> dict:
    """두 정의의 객체 모델을 테이블·컬럼·키 쌍으로 맞대어 잰다 (이름은 따로 센다)"""
    gt = {o["source"]["table"]: n for n, o in got["object_types"].items()}
    rt = {o["source"]["table"]: n for n, o in ref["object_types"].items()}
    both = sorted(set(gt) & set(rt))
    props = Counter()
    diffs: list[str] = []
    for table in both:
        go, ro = got["object_types"][gt[table]], ref["object_types"][rt[table]]
        gcols = {_col(n, p): (n, p) for n, p in go["properties"].items()}
        props["object_name_same"] += gt[table] == rt[table]
        props["pk_same"] += go["source"].get("primary_key") == ro["source"].get("primary_key")
        for rn, rp in ro["properties"].items():
            props["ref"] += 1
            hit = gcols.get(_col(rn, rp))
            if not hit:
                diffs.append(f"{rt[table]}.{rn}: 변환 결과에 없음")
                continue
            gn, gp = hit
            props["found"] += 1
            props["name_same"] += gn == rn
            props["type_same"] += gp["type"] == rp["type"]
            props["required_same"] += bool(gp.get("required")) == bool(rp.get("required"))
            if rp["type"] == "enum":
                props["enum_ref"] += 1
                props["enum_same"] += gp.get("type") == "enum" and set(gp.get("values", [])) == set(rp["values"])
            if gn != rn:
                diffs.append(f"{rt[table]}.{rn}: 이름이 다름 ({gn})")
            elif gp["type"] != rp["type"]:
                diffs.append(f"{rt[table]}.{rn}: 타입이 다름 ({gp['type']} / 정의 {rp['type']})")
    gl = {_link_key(got, lt): (n, lt) for n, lt in got["link_types"].items()}
    links = Counter()
    for rn, rl in ref["link_types"].items():
        links["ref"] += 1
        hit = gl.get(_link_key(ref, rl))
        if not hit:
            diffs.append(f"링크 {rn}: 변환 결과에 없음")
            continue
        links["found"] += 1
        ge, re_ = _link_ends(hit[1]), _link_ends(rl)
        same = all(ge.get(_rename_to(got, ref, obj)) == end for obj, end in re_.items())
        links["end_names_same"] += same
        if not same:
            diffs.append(f"링크 {rn}: 끝 이름이 다름 ({'/'.join(ge.values())} / 정의 {'/'.join(re_.values())})")
    return {"objects": {"ref": len(rt), "found": len(both), "extra": sorted(gt[t] for t in set(gt) - set(rt)),
                        "missing": sorted(rt[t] for t in set(rt) - set(gt)),
                        "name_same": props.pop("object_name_same", 0), "pk_same": props.pop("pk_same", 0)},
            "properties": dict(props), "links": dict(links), "diffs": diffs}


def _rename_to(got: dict, ref: dict, ref_obj: str) -> str:
    """ref 객체 이름 → 같은 테이블을 쓰는 got 객체 이름"""
    table = ref["object_types"][ref_obj]["source"]["table"]
    return next((n for n, o in got["object_types"].items() if o["source"]["table"] == table), ref_obj)


def suggest_alignment(got: dict, ref: dict) -> dict:
    """같은 테이블·컬럼·키 쌍을 근거로 이름 맞춤안을 만든다. 사람이 확인해 검토 기록으로 확정한다"""
    objects, properties, links = {}, {}, {}
    for gname, go in got["object_types"].items():
        rname = next((n for n, o in ref["object_types"].items()
                      if o["source"]["table"] == go["source"]["table"]), None)
        if not rname:
            continue
        if rname != gname:
            objects[gname] = rname
        rcols = {_col(n, p): n for n, p in ref["object_types"][rname]["properties"].items()}
        for pn in go["properties"]:
            rp = rcols.get(pn)
            if rp and rp != pn:
                properties[f"{gname}.{pn}"] = rp
    rl = {_link_key(ref, lt): (n, lt) for n, lt in ref["link_types"].items()}
    for gname, glt in got["link_types"].items():
        hit = rl.get(_link_key(got, glt))
        if not hit:
            continue
        rname, rlt = hit
        new = {"name": rname} if rname != gname else {}
        ends = _link_ends(rlt)
        to_ref = {o: objects.get(o, o) for o in (glt["from"], glt["to"])}
        fwd, rev = ends.get(to_ref[glt["from"]]), ends.get(to_ref[glt["to"]])
        if fwd and fwd != glt["forward_name"]:
            new["forward_name"] = fwd
        if rev and rev != glt["reverse_name"]:
            new["reverse_name"] = rev
        if new:
            links[gname] = new
    return {"objects": objects, "properties": properties, "links": links}


def apply_alignment(data: dict, align: dict, by: str = "", reason: str = "") -> tuple[dict, list[dict]]:
    """이름 맞춤을 정의에 적용한다. 바뀐 것은 모두 수정 기록(log)으로 남긴다"""
    import copy
    d = copy.deepcopy(data)
    log: list[dict] = []

    def rec(target, before, after):
        log.append({"target": target, "change": "rename", "before": before, "after": after,
                    "reason": reason, "by": by})

    for key, new in (align.get("properties") or {}).items():
        obj, pn = key.split(".", 1)
        props = d["object_types"][obj]["properties"]
        p = props.pop(pn)
        p.setdefault("column", pn)
        props[new] = p
        if d["object_types"][obj].get("title_property") == pn:
            d["object_types"][obj]["title_property"] = new
        rec(f"property:{key}", pn, new)
    for old, new in (align.get("objects") or {}).items():
        d["object_types"] = {(new if k == old else k): v for k, v in d["object_types"].items()}
        for lt in d["link_types"].values():
            for side in ("from", "to"):
                if lt[side] == old:
                    lt[side] = new
        rec(f"object:{old}", old, new)
    for old, ch in (align.get("links") or {}).items():
        lt = d["link_types"].pop(old)
        for f in ("forward_name", "reverse_name"):
            if f in ch:
                rec(f"link:{old}.{f}", lt[f], ch[f])
                lt[f] = ch[f]
        name = ch.get("name", old)
        if name != old:
            rec(f"link:{old}", old, name)
        d["link_types"][name] = lt
    return d, log


def combine(objects: dict, ops: dict, version: str = "0.9.0") -> dict:
    """DB 에서 온 객체 모델 + 운영 정의의 운영 계층(권한·보안·구독·인터페이스·Function·Action·상태 머신)"""
    import copy
    d = copy.deepcopy(objects)
    d["ontology"] = {**ops["ontology"], "version": version}
    d["datasource"] = copy.deepcopy(ops["datasource"])
    for k in OPERATIONAL_KEYS:
        if k in ops:
            d[k] = copy.deepcopy(ops[k])
    for name, ot in d["object_types"].items():
        src = ops["object_types"].get(name)
        if not src:
            continue
        for k in OBJECT_OPERATIONAL:
            if k in src:
                ot[k] = copy.deepcopy(src[k])
        # 새 키를 만드는 방식(id_strategy 등)도 DB 스키마에는 없는 운영 정보다
        for k, v in src.get("source", {}).items():
            if k not in ("table", "primary_key"):
                ot["source"][k] = copy.deepcopy(v)
    return d
