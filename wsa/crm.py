"""Private contact profiles and follow-up views. All mutations are user-approved."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import json
import re
import sqlite3
import unicodedata

from . import direct
from .privacy import redact_text
from .store import PROFILE_SCHEMA, connect, now_iso

CONFIRM = "update contact profiles"
VISIBILITY_CONFIRM = "update contact visibility"
FIELDS = {"category":40, "notes":2000, "company":100, "role":80, "context":160, "priority":8, "next_followup":160, "cadence_days":4, "wechat_id":64}
HIDDEN_KEYS = ("hidden", "hidden_at", "hidden_reason")
PRIORITIES = ("核心", "重要", "普通")
MANUAL = ("manual", "dashboard-text")
RULES = (
    ("客户", ("客户", "采购订单", "采购需求"), ("采购", "报价", "订单")),
    ("合作伙伴", ("合作伙伴", "合作协议", "合作项目"), ("合作", "方案", "合同")),
    ("同事", ("同事", "部门例会", "团队周报"), ("例会", "周报")),
    ("同学", ("同学会", "老同学", "校友会"), ("同学", "校友")),
)
TOPICS = ("投资", "融资", "电商", "人工智能", "合同", "报价", "发票", "会议", "项目", "供应商")


def _key(s):
    return unicodedata.normalize("NFKC", s).strip().casefold()


def _text(s, n, *, multiline=False):
    if not isinstance(s, str) or len(s)>n or any(ord(c)<32 and not (multiline and c in "\r\n\t") for c in s):
        raise ValueError("档案字段格式或长度不正确。")
    return s.strip() if multiline else " ".join(s.split())


def tags(value):
    if isinstance(value, str):
        value = re.split(r"[,，、;；\n]", value)
    if not isinstance(value, list):
        raise ValueError("标签须为列表。")
    result = {}
    for raw in value:
        item = _text(raw, 60)
        if re.search(r"[,，、;；]",item):
            raise ValueError("请将多个标签分开提供。")
        if item:
            result.setdefault(_key(item),item)
    return list(result.values())


def _patch(old, change):
    if not change or set(change)-set(FIELDS)-{"tags","add_tags","remove_tags","append_notes"}:
        raise ValueError("请核对要更新的档案字段。")
    result = dict(old)
    for field,limit in FIELDS.items():
        if field not in change:
            continue
        if field=="cadence_days":
            raw_val = change[field]
            if type(raw_val) is int:
                from .maintenance import parse_cadence_days
                value = str(parse_cadence_days(raw_val))
            else:
                value = _text(raw_val, limit)
                if value:
                    from .maintenance import parse_cadence_days
                    value = str(parse_cadence_days(value))
        else:
            value = _text(change[field],limit,multiline=field=="notes")
        if field=="priority" and value and value not in PRIORITIES:
            raise ValueError("重要程度须为核心、重要或普通。")
        if field=="category" and re.search(r"[,，、;；]",value):
            raise ValueError("每位联系人仅可设置一个分类。")
        if value:
            result[field]=value
        else:
            result.pop(field,None)
    if "append_notes" in change:
        addition=_text(change["append_notes"],2000,multiline=True)
        if "notes" in change or not addition:
            raise ValueError("请单独指定要追加的备注。")
        result["notes"]=_text("\n".join(filter(None,[old.get("notes"),addition])),2000,multiline=True)
    if {"tags","add_tags","remove_tags"} & change.keys():
        if "tags" in change and ("add_tags" in change or "remove_tags" in change):
            raise ValueError("替换和增删标签不能混用。")
        for key in ("tags","add_tags","remove_tags"):
            if key in change and not isinstance(change[key],list):
                raise ValueError("标签须为列表。")
        added=tags(change.get("add_tags",[]))
        removed={_key(t) for t in tags(change.get("remove_tags",[]))}
        if removed & {_key(t) for t in added}:
            raise ValueError("同一标签不能同时增加和移除。")
        values=tags(tags(change.get("tags",old.get("tags","")))+added)
        values=[v for v in values if _key(v) not in removed]
        if len(values)>50:
            raise ValueError("每人最多 50 个标签。")
        if values:
            result["tags"]=", ".join(values)
        else:
            result.pop("tags",None)
    return result


def _version(name, fields, last_id):
    raw=json.dumps([name,fields,last_id],ensure_ascii=False,sort_keys=True)
    return sha256(raw.encode()).hexdigest()[:24]


def _load(conn,name):
    row=conn.execute("select fields_json from contact_enrichments where person_name=?",(name,)).fetchone()
    fields=json.loads(row[0]) if row else {}
    if not isinstance(fields,dict):
        raise ValueError("原有档案异常，未更改。")
    events=[]
    if conn.execute("select 1 from sqlite_master where name='contact_profile_events'").fetchone():
        events=conn.execute("""select id,changed_at,before_json,after_json from contact_profile_events
                           where person_name=? order by id desc limit 20""",(name,)).fetchall()
    return fields, _version(name,fields,events[0][0] if events else 0), events


def apply_profile_patch(conn, name, patch):
    """Shared-connection profile write. Caller owns transaction and version check."""
    patch = {k: v for k, v in patch.items() if k not in ("name", "version")}
    old, _, _ = _load(conn, name)
    new = _patch(old, patch)
    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    if changed:
        stamp = now_iso()
        conn.execute("""insert into contact_enrichments(person_name,source,fields_json,raw_text,imported_at,updated_at)
                values(?,'workbuddy',?,'',?,?) on conflict(person_name) do update set
                fields_json=excluded.fields_json,updated_at=excluded.updated_at""",
                (name, json.dumps(new, ensure_ascii=False), stamp, stamp))
        values = [json.dumps({k: fields.get(k) for k in changed}, ensure_ascii=False) for fields in (old, new)]
        conn.execute("""insert into contact_profile_events(person_name,changed_at,before_json,after_json)
                        values(?,?,?,?)""", (name, stamp, *values))
        if "wechat_id" in changed:
            from .store import ensure_people_wechat_id_column
            ensure_people_wechat_id_column(conn)
            conn.execute("update people set wechat_id=? where name=?", (new.get("wechat_id") or None, name))
    _, version, _ = _load(conn, name)
    return dict(version=version, changed=changed)


def update(db, data):
    if (set(data)!={"changes","confirmed","confirmation_text"} or data["confirmed"] is not True
            or data["confirmation_text"]!=CONFIRM):
        raise ValueError("请先确认要修改的联系人和档案内容。")
    changes=data["changes"]
    if not isinstance(changes,list) or not 1<=len(changes)<=30:
        raise ValueError("每次请提供 1 至 30 位联系人。")
    from .contact_directory import _eligible
    seen=set()
    results=[]
    if not db.is_file():
        raise ValueError("资料库尚未初始化。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        active_token = direct.ACTIVE.set(True)
        try:
            with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as reader:
                reader.row_factory=conn.row_factory
                reader.execute("pragma query_only=on")
                allowed={r["display_name"] for r in _eligible(reader,db)}
        finally:
            direct.ACTIVE.reset(active_token)
        if not conn.execute("select 1 from sqlite_master where name='contact_profile_events'").fetchone():
            for ddl in PROFILE_SCHEMA.split(";"):
                if ddl.strip():
                    conn.execute(ddl)
        for change in changes:
            if not isinstance(change,dict) or not isinstance(change.get("name"),str):
                raise ValueError("需要明确的联系人名称。")
            patch=change.copy()
            name=patch.pop("name")
            if name not in allowed or name in seen:
                raise ValueError("联系人不在有效私聊名单中或重复出现。")
            seen.add(name)
            _,version,_=_load(conn,name)
            if patch.pop("version",None)!=version:
                raise ValueError("档案已有变化，请重新核对。")
            saved = apply_profile_patch(conn, name, patch)
            results.append(dict(name=name,changed=saved["changed"],version=saved["version"]))
    return dict(items=results)


def is_hidden(fields) -> bool:
    if not isinstance(fields, dict):
        return False
    val = fields.get("hidden")
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


def hidden_names(conn) -> set[str]:
    if not conn.execute("select 1 from sqlite_master where type='table' and name='contact_enrichments'").fetchone():
        return set()
    names = set()
    for row in conn.execute("select person_name, fields_json from contact_enrichments"):
        try:
            fields = json.loads(row[1] or "{}")
        except (TypeError, ValueError):
            continue
        if is_hidden(fields):
            names.add(row[0])
    return names


def list_hidden_contacts(db, data=None):
    data = data or {}
    if set(data):
        raise ValueError("查询已隐藏联系人不接受额外参数。")
    if not Path(db).is_file():
        return dict(items=[], total=0)
    items = []
    with closing(direct.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("pragma query_only=on")
        if conn.execute("select 1 from sqlite_master where type='table' and name='contact_enrichments'").fetchone():
            for row in conn.execute("select person_name, fields_json, updated_at from contact_enrichments order by updated_at desc, person_name asc"):
                try:
                    fields = json.loads(row[1] or "{}")
                except (TypeError, ValueError):
                    continue
                if is_hidden(fields):
                    items.append(dict(
                        name=row[0],
                        hidden_at=fields.get("hidden_at") or row[2],
                        reason=redact_text(str(fields.get("hidden_reason") or "")),
                    ))
    return dict(items=items, total=len(items))


def set_contact_visibility(db, data):
    allowed_keys = {"name", "visible", "reason", "confirmed", "confirmation_text"}
    if (set(data) - allowed_keys or not {"name", "visible", "confirmed", "confirmation_text"} <= set(data)
            or data["confirmed"] is not True or data["confirmation_text"] != VISIBILITY_CONFIRM):
        raise ValueError("请先确认要隐藏或恢复显示的联系人。")
    name = _text(data["name"], 120) if isinstance(data.get("name"), str) else ""
    visible = data["visible"]
    if not name or type(visible) is not bool:
        raise ValueError("请提供明确的联系人名称和布尔值 visible。")
    reason = _text(data.get("reason", ""), 200) if "reason" in data and data["reason"] is not None else ""
    if not Path(db).is_file():
        raise ValueError("资料库尚未初始化。")
    from .contact_directory import _eligible
    with connect(db) as conn:
        conn.execute("begin immediate")
        if not conn.execute("select 1 from sqlite_master where name='contact_profile_events'").fetchone():
            for ddl in PROFILE_SCHEMA.split(";"):
                if ddl.strip():
                    conn.execute(ddl)
        old, _, _ = _load(conn, name)
        was_hidden = is_hidden(old)
        if not visible:
            if not was_hidden:
                with closing(direct.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as reader:
                    reader.row_factory = conn.row_factory
                    reader.execute("pragma query_only=on")
                    allowed = {r["display_name"] for r in _eligible(reader, Path(db).resolve())}
                if name not in allowed:
                    raise ValueError("联系人不在当前有效私聊名单中。")
            new = dict(old)
            stamp = now_iso()
            new["hidden"] = "1"
            new["hidden_at"] = old.get("hidden_at") or stamp
            if reason:
                new["hidden_reason"] = reason
            elif "hidden_reason" not in new:
                new.pop("hidden_reason", None)
        else:
            if not was_hidden:
                return dict(name=name, visible=True, changed=False)
            new = {k: v for k, v in old.items() if k not in HIDDEN_KEYS}
            stamp = now_iso()
        changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
        if changed:
            conn.execute("""insert into contact_enrichments(person_name,source,fields_json,raw_text,imported_at,updated_at)
                    values(?,'workbuddy',?,'',?,?) on conflict(person_name) do update set
                    fields_json=excluded.fields_json,updated_at=excluded.updated_at""",
                    (name, json.dumps(new, ensure_ascii=False), stamp, stamp))
            values = [json.dumps({k: fields.get(k) for k in changed}, ensure_ascii=False) for fields in (old, new)]
            conn.execute("""insert into contact_profile_events(person_name,changed_at,before_json,after_json)
                            values(?,?,?,?)""", (name, stamp, *values))
        return dict(name=name, visible=visible, changed=bool(changed),
                    hidden_at=None if visible else new.get("hidden_at"))


def suggestions(card):
    from . import profile_advisor
    fields = {k: card.get(k, "") for k in FIELDS}
    return profile_advisor.suggest_contact(card, fields, card.get("tag_list", []))


def get(db,data):
    from .contact_directory import read_directory
    if set(data)-{"name","suggest","history"} or not isinstance(data.get("name"),str) or any(
            type(data[k]) is not bool for k in ("suggest","history") if k in data):
        raise ValueError("请指定一位联系人。")
    name=data["name"]
    card=read_directory(db,name=name)["contact"]
    if not card:
        raise ValueError("没有匹配的有效私聊档案。")
    with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("begin")
        fields,version,events=_load(conn,name)
    result=dict(name=name,version=version,fields={k:fields.get(k,"") for k in FIELDS},
                tags=tags(fields.get("tags","")),tasks=card["tasks"])
    if data.get("suggest"):
        from . import profile_advisor
        with closing(direct.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as rconn:
            rconn.row_factory = sqlite3.Row
            rconn.execute("pragma query_only=on")
            rconn.execute("begin")
            s_items = profile_advisor.directory_suggestions(db, name=name, conn=rconn, cards=[card])
        result["suggestions"]=s_items
        result["topics"]=[dict(value=s["proposed_value"], last_evidence_at=s["last_evidence_at"],
                               evidence_refs=s["evidence_refs"]) for s in s_items if s["field"]=="topic"]
    if data.get("history"):
        result["history"]=[dict(at=at,before=json.loads(old),after=json.loads(new)) for _,at,old,new in events]
    return result


def dimensions(cards):
    groups={}
    for field in ("categories","tags"):
        buckets=defaultdict(list)
        for c in cards:
            values=[c["category"]] if field=="categories" else c["tag_list"]
            for value in values or [""]:
                buckets[_key(value)].append((value,c))
        groups[field]=[dict(value=items[0][0],label=items[0][0] or ("未分类" if field=="categories" else "无标签"),
                            count=len(items),members=[c["name"] for _,c in items],
                            open_count=sum(c["open_count"] for _,c in items))
                       for _,items in sorted(buckets.items(),key=lambda p:(bool(p[0]),-len(p[1]),p[0]))]
    return groups


def query(db,data):
    from .contact_directory import read_directory
    if set(data)-{"view","category","tag","incomplete","status","actor","page","name_query","assignee","joint"}:
        raise ValueError("不支持的筛选条件。")
    view=data.get("view","contacts")
    page=data.get("page",1)
    if view not in ("contacts","categories","tags","tasks") or type(page) is not int or page<1:
        raise ValueError("视图或页码不正确。")
    if type(data.get("incomplete",False)) is not bool:
        raise ValueError("incomplete 必须为布尔值。")
    if any(not isinstance(v,str) for k,v in data.items() if k not in ("page","incomplete","joint")):
        raise ValueError("筛选值须为文字。")
    if data.get("actor","all") not in ("me","other","unknown","all") or data.get("status","all") not in ("candidate","open","done","ignored","today","overdue","all"):
        raise ValueError("待办筛选值无效。")
    assignee = data.get("assignee", "all")
    if assignee not in ("me", "other", "unknown", "all") or ("joint" in data and type(data["joint"]) is not bool):
        raise ValueError("待办参与人或约见筛选值无效。")
    if view!="tasks" and ("actor" in data or "status" in data or "assignee" in data or "joint" in data):
        raise ValueError("请在待办视图筛选责任人和状态。")
    crm=read_directory(db)["crm"]
    cards=[c for c in crm["contacts"]
           if ("category" not in data or _key(c["category"])==_key(data["category"]))
           and ("tag" not in data or _key(data["tag"]) in {_key(t) for t in (c["tag_list"] or [""])})
           and (not data.get("incomplete") or c["missing_fields"])
           and _key(data.get("name_query","")) in _key(c["name"])]
    if view=="contacts":
        items=[{k:c[k] for k in ("name","category","tag_list","priority","missing_fields","open_count","candidate_count")} for c in cards]
    elif view=="tasks":
        names={c["name"] for c in cards}
        items=[t for t in crm["tasks"] if t["name"] in names
               and data.get("status","all") in (t["status"],t["stage"],"all")
               and data.get("actor",t["actor"]) in (t["actor"],"all")
               and (assignee == "all" or (t["actor"] != "unknown" and t["actor"] == assignee) or (t["actor"] == "unknown" and t.get("followup_actor") == assignee))
               and ("joint" not in data or t.get("joint", False) == data["joint"])]
    else:
        items=dimensions(cards)[view]
    return dict(view=view,total=len(items),page=page,more=len(items)>page*20,items=items[(page-1)*20:page*20])


def _norm(value):
    return re.sub(r"\s+", "", value or "")


def _match_task_events(events, evidence, title):
    ne, nt = _norm(evidence), _norm(title)
    out = []
    for e in events:
        if e.get("kind", "text") not in ("text", "quote") or not e.get("extractable", True):
            continue
        es = _norm(e.get("summary", ""))
        if not es:
            continue
        if (ne and (ne in es or (len(es) >= 3 and es in ne))) or (nt and (nt in es or (len(es) >= 3 and es in nt))):
            out.append(e)
    return out


def _canonical_actor(evidence, direction, joint=False):
    from . import task_extract
    if joint:
        return "unknown"
    a = task_extract.actor_for_clause(evidence, direction)
    return a if a in ("me", "other") else "unknown"


def task_view(conn, groups, messages, today):
    from . import crm22, group_friends, task_extract
    by_capture = {r["cid"]: name for name, rows in groups.items() for r in rows}
    group_by_cid = group_friends.group_source_map(conn)
    has_meta = crm22.has_tables(conn)
    meta_map = {r["task_id"]: r for r in conn.execute("select * from crm22_task_meta")} if has_meta else {}
    from . import commitments as _commitments
    progress_map = _commitments.load_progress_map(conn)

    ordered_name_events = {}
    for name, rows in groups.items():
        ordered_name_events[name] = [e for r in reversed(rows) for e in messages.get(r["cid"], [])]

    task_rows = {}
    for row in conn.execute("""select t.id,t.revision,t.status,t.title,t.evidence,t.actor,t.due,
                      s.capture_id,c.captured_at,p.name as owner
             from commitments t join commitment_sources s on t.id=s.task_id
             join captures c on c.id=s.capture_id join people p on p.id=t.owner_id
             where c.person_id=t.owner_id order by t.id desc,c.captured_at desc,s.capture_id desc"""):
        tid = row["id"]
        cid = row["capture_id"]
        if cid not in by_capture:
            continue
        if tid not in task_rows:
            task_rows[tid] = (row, [])
        cids = task_rows[tid][1]
        if cid not in cids:
            cids.append(cid)

    seen_candidate = {}
    merged_cids = {}
    skip_tids = set()
    for tid in sorted(task_rows):
        row, cids = task_rows[tid]
        if row["status"] != "candidate" or not cids:
            continue
        key = (by_capture.get(cids[0], row["owner"]), _norm(row["title"] or row["evidence"]))
        if not key[1]:
            continue
        keep = seen_candidate.get(key)
        if keep is None:
            seen_candidate[key] = tid
            merged_cids[tid] = list(cids)
            continue
        keep_cids = merged_cids.setdefault(keep, list(task_rows[keep][1]))
        for c in cids:
            if c not in keep_cids:
                keep_cids.append(c)
        skip_tids.add(tid)

    result = []
    for tid, (row, source_cids) in task_rows.items():
        if tid in skip_tids:
            continue
        source_cids = merged_cids.get(tid, source_cids)
        name = by_capture[source_cids[0]]
        m = meta_map.get(tid)
        pool = []
        for cid in source_cids:
            pool.extend(messages.get(cid, []))
        matched = _match_task_events(pool, row["evidence"], row["title"])
        contact_events = ordered_name_events.get(name, [])
        contact_eids = {e["evidence_id"] for e in contact_events}
        primary = None
        if m and m["primary_message"] and m["primary_message"] in contact_eids:
            primary = m["primary_message"]
        elif matched:
            primary = matched[0]["evidence_id"]
        elif m and m["primary_message"] in contact_eids:
            primary = m["primary_message"]

        dir0 = matched[0]["direction"] if matched and matched[0]["direction"] in ("incoming", "outgoing") else "unknown"
        joint = bool(m["joint"]) if m else False
        hist = bool(m["historical_review"]) if m else False
        followup = _canonical_actor(row["evidence"] or row["title"], dir0, joint=joint)
        if followup == "unknown" and m and m["followup_actor"] in ("me", "other"):
            # Only fall back to stored meta if it agrees with known direction or direction is unknown.
            if dir0 == "unknown":
                followup = m["followup_actor"]
        due = row["due"]
        stage = row["status"]
        if stage == "open" and due and not hist:
            stage = "overdue" if due < today else "today" if due == today else "open"

        lifecycle = None
        if row["status"] in ("candidate", "open") and not hist:
            src_eids = {e["evidence_id"] for e in pool}
            last_src_pos = max((idx for idx, e in enumerate(contact_events) if e["evidence_id"] in src_eids), default=-1)
            seen_text_after = 0
            for e in contact_events[last_src_pos + 1:]:
                if e.get("kind", "text") not in ("text", "quote") or not e.get("extractable", True):
                    continue
                seen_text_after += 1
                hm = task_extract.lifecycle_match(row["title"], row["evidence"], e["summary"],
                                                  joint=joint, is_next_message=(seen_text_after == 1))
                if hm:
                    lifecycle = dict(action=hm["action"], evidence_ref=e.get("evidence_id"), excerpt=hm["excerpt"][:100])
                    break

        prog = progress_map.get(tid, {})
        task_group = next((group_by_cid[c] for c in source_cids if c in group_by_cid), None)
        item_dict = dict(task_id=tid, revision=row["revision"], name=name,
                           lifecycle_hint=lifecycle,
                           title=redact_text(row["title"]), evidence=redact_text(row["evidence"]), actor=row["actor"],
                           suggested_actor=followup, status=row["status"], stage=stage, due=due,
                           progress_status=prog.get("progress_status", ""),
                           progress_note=redact_text(prog.get("progress_note", "")),
                           progress_updated_at=prog.get("progress_updated_at"),
                           joint=joint, historical_review=hist, followup_actor=followup,
                           due_basis=m["due_basis"] if m else "unknown",
                           primary_message=primary,
                           captured_at=row["captured_at"], capture_id=source_cids[0])
        if task_group:
            item_dict["group_name"] = task_group
        result.append(item_dict)
    order = ["overdue", "today", "open", "candidate", "done", "ignored"]
    result.sort(key=lambda t: (order.index(t["stage"]), t["due"] or "9999-12-31", -t["task_id"]))
    return result


def _merge_duplicate_candidates(conn):
    """Merge only duplicate candidate rows with identical owner and clause; keep one row."""
    groups = {}
    for r in conn.execute("select id,owner_id,evidence,title from commitments where status='candidate' order by id"):
        key = (r[1], _norm(r[3] or r[2]))
        groups.setdefault(key, []).append(r[0])
    merged = 0
    for ids in groups.values():
        if len(ids) < 2:
            continue
        keep = ids[0]
        for dup in ids[1:]:
            conn.execute("""insert or ignore into commitment_sources(task_id,capture_id,slot)
                select ?,capture_id,slot from commitment_sources where task_id=?""", (keep, dup))
            conn.execute("delete from commitments where id=?", (dup,))
            merged += 1
    # Second pass: same owner, overlapping source capture, and clause containment
    # (legacy full-sentence candidate vs cleaned specific-clause candidate).
    cand = [r for r in conn.execute("select id,owner_id,title,evidence from commitments where status='candidate' order by id")]
    for i, a in enumerate(cand):
        still = conn.execute("select 1 from commitments where id=? and status='candidate'", (a[0],)).fetchone()
        if not still:
            continue
        for b in cand[i + 1:]:
            if b[1] != a[1]:
                continue
            if not conn.execute("select 1 from commitments where id=? and status='candidate'", (b[0],)).fetchone():
                continue
            shared_src = conn.execute("""select 1 from commitment_sources s1 join commitment_sources s2
                on s1.capture_id=s2.capture_id where s1.task_id=? and s2.task_id=? limit 1""", (a[0], b[0])).fetchone()
            na, nb = _norm(a[2]), _norm(b[2])
            if shared_src and min(len(na), len(nb)) >= 4 and (na in nb or nb in na):
                shorter_id = a[0] if len(na) <= len(nb) else b[0]
                longer_id = b[0] if shorter_id == a[0] else a[0]
                keep, drop = (shorter_id, longer_id)
                conn.execute("""insert or ignore into commitment_sources(task_id,capture_id,slot)
                    select ?,capture_id,slot from commitment_sources where task_id=?""", (keep, drop))
                row_keep = conn.execute("select title from commitments where id=?", (keep,)).fetchone()
                conn.execute("update commitments set title=? where id=?", (row_keep[0], keep))
                conn.execute("delete from commitments where id=?", (drop,))
                merged += 1
    return merged


def scan(db):
    """Add candidates from permitted evidence only. Preserve all past decisions."""
    from .contact_directory import _eligible, conversation_events
    from . import commitments, crm22, local_extract, bubble_pixels
    if not db.is_file():
        raise ValueError("资料库尚未初始化。")

    # Read canonical events and model results outside the write transaction.
    with closing(direct.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
        reader.row_factory = sqlite3.Row
        reader.execute("pragma query_only=on")
        reader.execute("begin")
        eligible_rows = list(_eligible(reader, db))
        ids = [r["cid"] for r in eligible_rows]
        groups = defaultdict(list)
        owner_of_cid = {}
        for r in eligible_rows:
            groups[r["display_name"]].append(r)
            owner_of_cid[r["cid"]] = r["person_id"]
        canon_by_cid = conversation_events(reader, groups)

    provider = os.environ.get("WSA_EXTRACT_PROVIDER", "rules").strip() or "rules"
    model_items_by_cid = {}
    model_calls = model_fb = model_used = 0
    if provider not in ("rules", ""):
        for cid in sorted(ids):
            evs = [e for e in canon_by_cid.get(cid, []) if e.get("kind") == "text" and e.get("extractable")]
            for e in evs:
                model_calls += 1
                res = local_extract.extract_task(e["summary"], e["direction"], reference_at=e.get("message_at"),
                                                 evidence_ids=[e["evidence_id"]], provider=provider)
                if res.get("fallback"):
                    model_fb += 1
                elif res.get("source") == "ollama":
                    model_used += 1
                    model_items_by_cid.setdefault(cid, []).append((e, res))
    model_stats = dict(provider=provider if provider in ("rules", "ollama") else "rules",
                       calls=model_calls, model_candidates=model_used, fallbacks=model_fb,
                       model_code="MODEL_FALLBACK" if model_fb else None)

    with connect(db) as conn:
        conn.execute("begin immediate")
        before_ids = {r[0] for r in conn.execute("select id from commitments")}
        has_crm = crm22.has_tables(conn)
        if has_crm:
            if bubble_pixels.has_layouts(conn):
                bubble_pixels.backfill(conn, db)
            # Rebuild ordinals together; ignore-on-conflict would retain stale IDs.
            conn.execute("delete from crm22_sources where extractor='v2.2.0'")

        for cid in sorted(ids):
            commitments.sync(conn, cid, add_only=True, model_items=model_items_by_cid.get(cid))
            if has_crm:
                items = []
                for e in canon_by_cid.get(cid, []):
                    items.append(dict(
                        message_id=e["evidence_id"], owner_id=owner_of_cid[cid], kind=e["kind"],
                        direction=e["direction"], confidence=None, anchor_raw=e.get("anchor_raw"),
                        time_anchor=e.get("time_anchor"), time_basis=e.get("time_basis") or "unknown",
                        message_at=e.get("message_at")))
                crm22.index_messages(conn, cid, items)

        if has_crm:
            # Populate canonical primary_message and direction-bound followup_actor on meta.
            for row in conn.execute("""select t.id,t.evidence,t.title,s.capture_id from commitments t
                    join commitment_sources s on s.task_id=t.id order by s.capture_id asc""").fetchall():
                tid, cid = row[0], row[3]
                if cid not in owner_of_cid:
                    continue
                matched = _match_task_events(canon_by_cid.get(cid, []), row[1], row[2])
                mid = matched[0]["evidence_id"] if matched else None
                dir0 = matched[0]["direction"] if matched and matched[0]["direction"] in ("incoming", "outgoing") else "unknown"
                jrow = conn.execute("select joint from crm22_task_meta where task_id=?", (tid,)).fetchone()
                joint = bool(jrow[0]) if jrow else False
                fu = _canonical_actor(row[1] or row[2], dir0, joint=joint) if dir0 != "unknown" else "unknown"
                if mid:
                    conn.execute("""insert into crm22_task_meta(task_id,primary_message,followup_actor) values(?,?,?)
                        on conflict(task_id) do update set
                        primary_message=excluded.primary_message,
                        followup_actor=case when excluded.followup_actor in ('me','other') then excluded.followup_actor else crm22_task_meta.followup_actor end""",
                        (tid, mid, fu if fu in ("me", "other") else "unknown"))

        _merge_duplicate_candidates(conn)
        if has_crm:
            crm22.prune_orphans(conn)

        after_ids = {r[0] for r in conn.execute("select id from commitments")}
        return dict(scanned=len(ids), added=len(after_ids - before_ids), model=model_stats)
