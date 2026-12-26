"""v2.2 relationship category, long-term tag and recent-topic suggestions.

Suggestions never write profile fields. Confirmed values and explicit user
clears always win; identical rejected evidence is suppressed; media bodies
never participate. No sensitive traits are inferred.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re

from .crm22 import has_tables
from .privacy import redact_text

MAIN_CATEGORIES = (
    "商务关系", "合作关系", "职业关系", "投资关系",
    "社会关系", "家庭关系", "专业服务", "生活服务",
)
UNCATEGORIZED_LABEL = "未分类"

# Controlled sub-tags (02). 项目 is deliberately not auto-suggested from billing text.
CONTROLLED_TAGS = (
    "客户", "潜客", "供应商", "合作伙伴", "同事", "前同事", "投资人",
    "同学", "朋友", "家人", "保险", "咨询", "物业",
)
TOPIC_WORDS = ("发票", "会议", "报价", "合同", "电商", "融资", "投资", "人工智能")

THIRD_PARTY_COOP = re.compile(r"我和另一家|我和其他|对方和|他与|她与|第三方|别的门店|另一家门店|别家公司|友商之间")
DIRECT_COOP = re.compile(r"合作项目|合作协议|合作协议书|双方.{0,4}合作|与我们合作|与您合作|合作方案|战略合作|渠道合作|业务合作|合作对接")
PRO_SERVICE = re.compile(r"律师事务所|会计师(?:事务所)?|税务师|审计师|专利代理|知识产权代理|法律顾问")
PRO_MULTI_COOP = re.compile(r"合作")
PRO_REFUND_EXCL = re.compile(r"扣费|退款|已退|无意合作|合作取消")
LIFE_SERVICE = re.compile(r"物业|保险(?:顾问|经纪)?|场地维护|家政|维修服务|保洁服务|专属咨询|律师")
SERVICE_ACTION = re.compile(r"负责.{0,10}(?:您|你)|维护|专员|服务|保养|理赔")
BUSINESS_CLUE = re.compile(r"采购(?:订单|需求)?|下单|订购|客户订单")
SUBTAG_RULES = (
    ("物业", re.compile(r"物业(?:专员|公司|管家)?")),
    ("保险", re.compile(r"保险(?:顾问|经纪|理赔)")),
    ("供应商", re.compile(r"供应商|供货商|供货渠道|厂家直供")),
    ("合作伙伴", re.compile(r"合作伙伴|合作方|渠道合作|战略合作")),
    ("咨询", re.compile(r"咨询(?:服务|顾问)|顾问公司")),
)


def _digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def person_ref(name: str) -> str:
    return "p_" + sha256(name.encode("utf-8")).hexdigest()[:16]


def evidence_version(message_ids) -> str:
    return _digest(sorted(set(message_ids)))


def cleared_fields(conn, person_name: str) -> set[str]:
    """Fields the user explicitly cleared in the latest profile event."""
    cleared = set()
    try:
        rows = conn.execute("""select after_json from contact_profile_events
            where person_name=? order by id""", (person_name,)).fetchall()
    except Exception:
        return cleared
    for row in rows:
        raw = row[0] if not isinstance(row, dict) else row.get("after_json")
        try:
            after = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(after, dict):
            continue
        for k, v in after.items():
            if v in (None, "", []):
                cleared.add(k)
            else:
                cleared.discard(k)
    return cleared


def _confidence_label(score: float) -> str:
    return "高" if score >= 0.8 else "中" if score >= 0.6 else "低"


def suggest_contact(card: dict, fields: dict, tags: list[str], *,
                    cleared: set[str] | frozenset = frozenset(),
                    rejected: set[tuple[str, str, str]] = frozenset(),
                    accepted: set[tuple[str, str]] = frozenset()) -> list[dict]:
    """Compute suggestions in memory; caller decides persistence."""
    out = []
    seen = set()
    events = [e for e in card.get("timeline", [])
              if not e.get("group_name") and e.get("kind", "text") in ("text", "quote") and e.get("extractable", True)
              and (e.get("summary") or "").strip()]

    def emit(field, value, matched_events, reason, score, *, conflicts=None):
        if not matched_events:
            return
        if field == "category" and (fields.get("category") or "category" in cleared):
            return
        ev_ids = [e.get("evidence_id") or _digest([e["captured_at"], e["summary"]]) for e in matched_events]
        ev_version = evidence_version(ev_ids)
        if (field, value, ev_version) in rejected or (field, value) in accepted:
            return
        current_tags = {t.casefold() for t in tags}
        if field == "tag" and value.casefold() in current_tags:
            return
        if any(s["field"] == field and s["proposed_value"] == value for s in out):
            return
        key = (field, value, ev_version)
        if key in seen:
            return
        seen.add(key)
        display_ev = matched_events[-2:]
        last_at = max((e.get("captured_at") or "" for e in matched_events), default="")
        out.append({
            "suggestion_id": _digest(["crm22", field, value, ev_version]),
            "field": field, "current_value": fields.get("category", "") if field == "category" else "",
            "proposed_value": value, "value": value, "reason": reason,
            "excerpt": redact_text(display_ev[-1]["summary"])[:100],
            "captured_at": max((e.get("captured_at") or "" for e in display_ev), default=""),
            "confidence": score, "confidence_level": _confidence_label(score),
            "evidence_refs": [e.get("evidence_id") or _digest([e["captured_at"], e["summary"]]) for e in display_ev],
            "evidence_version": ev_version,
            "evidence_excerpt": [redact_text(e["summary"])[:100] for e in display_ev],
            "all_evidence_ids": sorted(set(ev_ids)),
            "last_evidence_at": last_at,
            "last_evidence_date": last_at[:10] if last_at else "",
            "conflicts": list(conflicts or []), "state": "pending", "source": "rules",
            "is_long_term": field in ("category", "tag"),
        })

    # 1. Main category suggestions (single confirmed main class only).
    life_events = [e for e in events if LIFE_SERVICE.search(e["summary"]) and SERVICE_ACTION.search(e["summary"])]
    if life_events:
        emit("category", "生活服务", life_events, "有明确的本地服务角色与服务行为证据", 0.86)

    coop_events = [e for e in events if DIRECT_COOP.search(e["summary"])
                   and not THIRD_PARTY_COOP.search(e["summary"]) and not re.search(r"扣费|退款|已退", e["summary"])]
    if coop_events:
        emit("category", "合作关系", coop_events, "出现双方直接合作事项且非第三方关系", 0.68)

    biz_events = [e for e in events if BUSINESS_CLUE.search(e["summary"]) and "退" not in e["summary"]]
    if biz_events:
        emit("category", "商务关系", biz_events, "出现采购或订单业务往来证据", 0.72)

    pro_events = [e for e in events if PRO_SERVICE.search(e["summary"])]
    if pro_events:
        emit("category", "专业服务", pro_events, "消息中出现明确的专业服务职业或机构角色", 0.80)

    coop_multi = [e for e in events if PRO_MULTI_COOP.search(e["summary"])
                  and not THIRD_PARTY_COOP.search(e["summary"]) and not PRO_REFUND_EXCL.search(e["summary"])]
    if len(coop_multi) >= 2:
        emit("category", "合作关系", coop_multi, "多次独立沟通提及合作事项且非第三方关系，建议核对为合作关系", 0.62)

    # 2. Recent topics: event-level themes, never auto-converted into tags.
    for word in TOPIC_WORDS:
        if word == "项目":
            continue
        matched = [e for e in events if word in e["summary"]
                   and not (word == "会议" and re.search(r"扣费项目", e["summary"]))]
        if matched:
            emit("topic", word, matched, f"近期消息涉及“{word}”主题，仅作近期主题不自动转长期标签", 0.84)

    # 3. Long-term tags require repeated independent evidence across distinct dates/captures.
    for tag, pattern in SUBTAG_RULES:
        matched = [e for e in events if pattern.search(e["summary"])
                   and not (tag == "合作伙伴" and THIRD_PARTY_COOP.search(e["summary"]))]
        days = { (e.get("time_anchor") or e.get("captured_at") or "")[:10] for e in matched }
        captures = { e.get("captured_at") for e in matched }
        if len(matched) >= 2 and (len(days) >= 2 or len(captures) >= 2):
            emit("tag", tag, matched, f"跨多次独立沟通出现“{tag}”服务特征，建议作为长期标签", 0.72)

    # 4. Cross-session recurring topic becomes a long-term tag candidate.
    for word in TOPIC_WORDS:
        matched = [e for e in events if word in e["summary"]]
        days = { (e.get("time_anchor") or e.get("captured_at") or "")[:10] for e in matched }
        if len(matched) >= 2 and len(days) >= 2:
            emit("tag", word, matched, f"“{word}”主题跨多天重复出现，可确认为长期标签", 0.66)

    order = {"category": 0, "tag": 1, "topic": 2}
    out.sort(key=lambda s: (order[s["field"]], -s["confidence"], s["proposed_value"]))
    return out[:12]


def persisted_states(conn, person_ids) -> tuple[set, set]:
    """Return (rejected triples, accepted pairs) from crm22_suggestions. Read-only."""
    rejected, accepted = set(), set()
    if not has_tables(conn) or not person_ids:
        return rejected, accepted
    marks = ",".join("?" for _ in person_ids)
    for row in conn.execute(
            f"select owner_id,field,proposed_value,evidence_version,state from crm22_suggestions "
            f"where state in ('rejected','accepted') and owner_id in ({marks})", list(person_ids)).fetchall():
        r = dict(row) if not isinstance(row, tuple) else dict(
            zip(("owner_id", "field", "proposed_value", "evidence_version", "state"), row))
        # Key by value + evidence_version; filter per contact outside for simplicity.
        if r["state"] == "rejected":
            rejected.add((r["owner_id"], r["field"], r["proposed_value"], r["evidence_version"]))
        else:
            accepted.add((r["owner_id"], r["field"], r["proposed_value"]))
    return rejected, accepted


def _open_readonly(db, direct):
    return direct.connect(__import__("pathlib").Path(db).resolve().as_uri() + "?mode=ro", uri=True)


def directory_suggestions(db, *, name=None, conn=None, cards=None, provider=None) -> list[dict]:
    """Read-only current suggestions for visible cards. Never writes the DB."""
    from contextlib import closing
    import sqlite3
    from pathlib import Path
    from . import direct

    own_conn = conn is None
    if own_conn:
        conn = _open_readonly(db, direct)
        conn.row_factory = sqlite3.Row
        conn.execute("pragma query_only=on")
        conn.execute("begin")
    try:
        if cards is None:
            data = read_directory_cached(db, name)
            cards = [data["contact"]] if name and data.get("contact") else (
                data["crm"]["contacts"] if not name else [])
        cards = [c for c in cards if c is not None]

        names = [c["name"] for c in cards]
        people_rows = conn.execute("select id, name from people").fetchall()
        id_to_name = {}
        name_to_ids = {}
        for r in people_rows:
            rid = r[0] if not isinstance(r, dict) else r["id"]
            rname = r[1] if not isinstance(r, dict) else r["name"]
            id_to_name[int(rid)] = rname
            name_to_ids.setdefault(rname, set()).add(int(rid))

        rejected_raw, accepted_raw = persisted_states(conn, list(id_to_name) or [-1])
        rejected, accepted = set(), set()
        for oid, field, val, evv in rejected_raw:
            pname = id_to_name.get(oid)
            if pname:
                rejected.add((pname, field, val, evv))
        for oid, field, val in accepted_raw:
            pname = id_to_name.get(oid)
            if pname:
                accepted.add((pname, field, val))

        full_events_by_name = {}
        if conn.execute("select 1 from sqlite_temp_master where name='allowed'").fetchone():
            from .contact_directory import _eligible, _conversation
            groups_all = {}
            for row in _eligible(conn, Path(db).resolve()):
                groups_all.setdefault(row["display_name"], []).append(row)
            msgs_all = _conversation(conn, groups_all) if groups_all else {}
            for nm, rlist in groups_all.items():
                tl = [ev for row in reversed(rlist) for ev in msgs_all[row["cid"]]]
                full_events_by_name[nm] = [dict(ev, summary=ev["summary"][:240]) for ev in tl]

        result = []
        for card in cards:
            cname = card["name"]
            if full_events_by_name.get(cname) is not None:
                card = dict(card, timeline=full_events_by_name[cname])
            ids = name_to_ids.get(cname, set())
            # Also count member owner ids whose primary display name is this card name.
            if ids and conn.execute("select 1 from contact_links where primary_id in (%s)" %
                                    ",".join("?" * len(ids)), list(ids)).fetchone():
                for (mid,) in conn.execute("select member_id from contact_links where primary_id in (%s)" %
                                           ",".join("?" * len(ids)), list(ids)).fetchall():
                    ids.add(int(mid))
            c_rej = {(f, v, ev) for (nm, f, v, ev) in rejected if nm == cname}
            c_acc = {(f, v) for (nm, f, v) in accepted if nm == cname}
            fields = {k: card.get(k, "") for k in ("category", "notes", "company", "role", "context", "priority", "next_followup")}
            clr = cleared_fields(conn, cname)
            items = suggest_contact(card, fields, card.get("tag_list", []), cleared=clr,
                                    rejected=c_rej, accepted=c_acc)
            prov = (provider or os.environ.get("WSA_EXTRACT_PROVIDER") or "rules").strip()
            if prov in ("ollama",):
                from . import local_extract
                text_evs = [e for e in card.get("timeline", [])
                            if not e.get("group_name") and e.get("kind", "text") in ("text", "quote") and e.get("extractable", True)][:10]
                contexts = [{"evidence_id": e.get("evidence_id"), "text": e.get("summary", "")} for e in text_evs]
                mres = local_extract.classify_profile(contexts, provider=prov)
                by_eid = {e.get("evidence_id"): e for e in text_evs}
                current_tags = {t.casefold() for t in card.get("tag_list", [])}
                if mres.get("fallback"):
                    for s in items:
                        s["model_code"] = "MODEL_FALLBACK"
                for mi in (mres.get("items") or []):
                    fld, val, refs = mi["field"], mi["proposed_value"], mi["evidence_refs"]
                    matched = [by_eid[r] for r in refs if r in by_eid]
                    if not matched or len(matched) != len(refs):
                        continue
                    if fld == "category" and (fields.get("category") or "category" in clr):
                        continue
                    if fld == "tag" and val.casefold() in current_tags:
                        continue
                    ev_version = evidence_version(refs)
                    if (fld, val, ev_version) in c_rej or (fld, val) in c_acc:
                        continue
                    if any(s["field"] == fld and s["proposed_value"] == val for s in items):
                        continue
                    last_at = max((e.get("captured_at") or "" for e in matched), default="")
                    items.append({
                        "suggestion_id": _digest(["crm22", fld, val, ev_version]),
                        "field": fld, "current_value": fields.get("category", "") if fld == "category" else "",
                        "proposed_value": val, "value": val, "reason": "本地模型结构化建议（需本人确认）",
                        "excerpt": redact_text(matched[-1]["summary"])[:100],
                        "captured_at": last_at, "confidence": 0.65, "confidence_level": "中",
                        "evidence_refs": refs, "evidence_version": ev_version,
                        "evidence_excerpt": [redact_text(e["summary"])[:100] for e in matched[:2]],
                        "all_evidence_ids": refs, "last_evidence_at": last_at,
                        "last_evidence_date": last_at[:10] if last_at else "",
                        "conflicts": [], "state": "pending", "source": "ollama", "model_code": None,
                        "is_long_term": fld in ("category", "tag"),
                    })
            ambiguous = card.get("identity_warning")
            for s in items:
                if ambiguous:
                    s["conflicts"].append("存在同名或别名归属待核对")
                s["name"] = cname
                s["person_ref"] = person_ref(cname)
            result.extend(items)
        order = {"category": 0, "tag": 1, "topic": 2}
        result.sort(key=lambda s: (s["name"], order.get(s["field"], 3), -s.get("confidence", 0)))
        return result
    finally:
        if own_conn:
            conn.close()


def read_directory_cached(db, name=None):
    from .contact_directory import read_directory
    return read_directory(db, name=name)
