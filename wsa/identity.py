"""Explicit, reversible identity links and single-capture assignment."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

from .layout import UNASSIGNED, uncertain_window, split_window
from .observations import OCRObservation
from . import messages
from .parser import extract_signals, is_noise_line
from .store import connect, init_db, now_iso, _ensure_person, _hash_text, _insert_capture_signals, SCHEMA_VERSION


def links(conn: sqlite3.Connection) -> dict[str, str]:
    if not conn.execute("select 1 from sqlite_master where type='table' and name='contact_links'").fetchone():
        return {}
    return dict(conn.execute(
        """select a.name,b.name from contact_links l
           join people a on l.member_id=a.id join people b on l.primary_id=b.id"""
    ))


def tagged(name: str, label: str) -> str:
    name, label = name.strip(), label.strip()
    if not name or is_noise_line(name) or name in UNASSIGNED:
        raise ValueError("请填写具体会话名称。")
    if len(name) > 80 or len(label) > 24 or any(c in name + label for c in "\r\n\x00"):
        raise ValueError("名称或区分备注过长，或含有换行。")
    result = f"{name}〔{label}〕" if label else name
    if len(result) > 80:
        raise ValueError("名称加上区分备注不能超过 80 个字。")
    return result


def _remember_legacy_clocks(conn: sqlite3.Connection, owner: int, target: int) -> None:
    # Before 1.5.2 only the person's latest clock was recorded. Preserve
    # attributable evidence before a move, without dating passive imports.
    conn.execute("""
        insert or ignore into capture_interactions(capture_id, interaction_at)
        select c.id, coalesce(m.message_at,c.captured_at)
        from captures c join people p on p.id=c.person_id
        left join message_times m on m.capture_id=c.id
        where c.person_id in (?,?) and c.source not like 'dashboard-%'
          and c.source not like 'verified:%' and c.source not like 'pending:%'
          and (c.source='manual' or coalesce(m.message_at,c.captured_at)=p.last_interaction_at)
    """, (owner, target))


def _refresh_clock(conn: sqlite3.Connection, person_id: int) -> None:
    conn.execute("""
        update people set updated_at=?, last_interaction_at=(
            select at from (
                select i.interaction_at as at from captures c
                join capture_interactions i on i.capture_id=c.id where c.person_id=people.id
                union all select occurred_at from relationship_sources where person_name=people.name
                union all select evidence_captured_at from relationship_candidates
                          where name=people.name and status='confirmed'
            ) where julianday(at) is not null order by julianday(at) desc limit 1
        ) where id=?
    """, (now_iso(), person_id))


LINK_CONFIRM = "update contact links"


def list_contact_links(db: Path | str, data: dict | None = None) -> dict:
    data = data or {}
    if set(data):
        raise ValueError("查询联系人合并关系不接受额外参数。")
    path = Path(db).resolve()
    if not path.is_file():
        return {"items": [], "total": 0}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("pragma query_only=on")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='contact_links'").fetchone():
            return {"items": [], "total": 0}
        has_conf = bool(conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone())
        if has_conf:
            rows = conn.execute("""select a.name, b.name, c.confirmed_at
                from contact_links l join people a on l.member_id=a.id join people b on l.primary_id=b.id
                left join contact_link_confirmations c on c.member_id=l.member_id and c.primary_id=l.primary_id
                order by b.name, a.name""").fetchall()
        else:
            rows = [(r[0], r[1], None) for r in conn.execute("""select a.name, b.name
                from contact_links l join people a on l.member_id=a.id join people b on l.primary_id=b.id
                order by b.name, a.name""").fetchall()]
        from .crm import hidden_names
        hidden = hidden_names(conn)
    items = [{"member_name": m, "primary_name": p, "confirmed_at": at}
             for m,p,at in rows if m not in hidden and p not in hidden]
    return {"items": items, "total": len(items)}


def _accounts(conn, ids):
    """Read identifiers from every member, including previously linked aliases."""
    from . import crm
    from .identity_review import key
    tables = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    has_id = any(r[1]=="wechat_id" for r in conn.execute("pragma table_info(people)"))
    found = set()
    if {"wechat_id","person_id"} <= {r[1] for r in conn.execute("pragma table_info(contact_friend_cards)")}:
        found.update(key(wx) for pid,wx in conn.execute("select person_id,wechat_id from contact_friend_cards") if pid in ids)
    for pid in ids:
        name = conn.execute("select name from people where id=?",(pid,)).fetchone()[0]
        if has_id:
            found.add(key(conn.execute("select wechat_id from people where id=?",(pid,)).fetchone()[0]))
        if "contact_enrichments" in tables:
            found.add(key(crm._load(conn,name)[0].get("wechat_id")))
    return found - {""}


def _family(conn, primary_id):
    return {primary_id} | {r[0] for r in conn.execute(
        "select member_id from contact_links where primary_id=?", (primary_id,))}


def _plan(conn, action, member, primary):
    from . import crm, direct, governance
    if action not in ("link","unlink") or not all(
            isinstance(v,str) and v.strip()==v and direct.acceptable(v) and v not in UNASSIGNED
            for v in (member,primary)) or member == primary:
        raise ValueError("请选择两个不同的有效私聊联系人。")
    hidden = crm.hidden_names(conn)
    if member in hidden or primary in hidden:
        raise ValueError("联系人不可见，不能操作。")
    records = {name:pid for pid,name in conn.execute(
        "select id,name from people where name in (?,?)", (member,primary))}
    if len(records)!=2:
        raise ValueError("联系人不存在或不可见。")
    mid,pid=records[member],records[primary]
    family = _family(conn,pid)
    if action=="link" and (mid in family or len(_family(conn,mid))>1 or
            conn.execute("select 1 from contact_links where member_id in (?,?)",(mid,pid)).fetchone()):
        raise ValueError("已有合并关系，请先核对并撤销原关联。")
    if action=="unlink" and mid not in family:
        raise ValueError("待撤销的合并关系已变化。")
    ids = family | {mid}
    if any(n in hidden for i,n in conn.execute("select id,name from people") if i in ids):
        raise ValueError("关联中有隐藏联系人，不能操作。")
    from .group_friends import group_source_map
    groups = group_source_map(conn)
    captures = sorted((cid,owner) for cid,owner,title in direct.visible(conn)
                      if owner in ids and cid not in groups)
    if action=="link" and not {mid,pid} <= {owner for _,owner in captures}:
        raise ValueError("仅可合并有实际私聊证据的联系人。")
    left,right = _accounts(conn,{mid}),_accounts(conn,family-{mid})
    conflict = len(left|right)>1
    if action=="link" and conflict:
        raise ValueError("微信号冲突，请先核对联系人及关联资料卡。")
    identity = ("conflict" if conflict else "same_account" if left and right else "unverified")
    profiles = [crm._load(conn,n)[1] for n in sorted(records)]
    cards = []
    if {"person_id","card_id","updated_at","nickname","remark"} <= {
            r[1] for r in conn.execute("pragma table_info(contact_friend_cards)")}:
        cards = sorted((cid,owner,stamp) for cid,owner,stamp,nick,remark in conn.execute(
            "select card_id,person_id,updated_at,nickname,remark from contact_friend_cards")
            if owner in ids or nick in records or remark in records)
    plan = dict(action=action, member_name=member, primary_name=primary, identity=identity,
                member_captures=sum(owner==mid for _,owner in captures),
                primary_captures=sum(owner!=mid for _,owner in captures), related_cards=len(cards),
                preserves_originals=True)
    return plan, governance.digest([plan,mid,pid,sorted(family),captures,profiles,cards,sorted(left),sorted(right)])


def _scope(path):
    from .workbuddy import SESSION_SCOPE
    from .governance import digest
    return "contact-link:" + digest([str(path),SESSION_SCOPE.get()])


def _card_plan(conn, path, action, cid, primary):
    from . import crm, direct, governance
    from .contact_directory import read_directory
    from .identity_review import key
    if not all(isinstance(x,str) and x.strip()==x and x for x in (cid, primary)):
        raise ValueError("请指定资料卡和完整联系人名称。")
    directory = read_directory(path)["crm"]
    person = next((c for c in directory["contacts"] if c["name"]==primary),None)
    card = next((c for c in directory["friend_cards"] if c["card_id"]==cid),None)
    row = conn.execute("select id from people where name=?", (primary,)).fetchone()
    if not person or not card or not row or not direct.acceptable(primary):
        raise ValueError("资料卡或目标联系人不可见。")
    pid = row[0]
    family = _family(conn,pid)
    account = key(card.get("wechat_id"))
    ids = _accounts(conn,family)
    if action=="bind_card":
        from .group_friends import group_source_map
        groups = group_source_map(conn)
        if not any(owner in family and cap not in groups for cap,owner,_ in direct.visible(conn)):
            raise ValueError("请先核实有效私聊。")
        if card.get("person_id") is not None or person.get("friend_card") or any(
                (c.get("friend_card") or {}).get("card_id")==cid for c in directory["contacts"]):
            raise ValueError("已有资料卡关联，不能覆盖。")
        if not account or (ids and ids != {account}):
            raise ValueError("微信号缺失或冲突，请先核对。")
        if person.get("identity_warning") or person.get("alias_candidates"):
            raise ValueError("请先消除联系人身份歧义。")
        if any(key(wx)==account and owner not in family for owner,wx in conn.execute(
                "select id,wechat_id from people where wechat_id is not null")):
            raise ValueError("微信号已属于其他联系人。")
        if any(key(wx)==account and other!=cid for other,wx in conn.execute(
                "select card_id,wechat_id from contact_friend_cards")):
            raise ValueError("多张资料卡使用同一微信号。")
        if any(owner in family for owner, in conn.execute(
                "select person_id from contact_friend_cards where person_id is not null")):
            raise ValueError("该联系人的关联档案已绑定资料卡。")
    else:
        last = conn.execute("""select changed_fields from contact_friend_card_events
            where card_id=? and changed_fields like '%person_id%' order by id desc limit 1""",(cid,)).fetchone()
        if (card.get("person_id") not in family or not last
                or last[0] != '["person_id", "manual_binding"]'):
            raise ValueError("仅可撤销在此处确认的手工关联。")
    plan = dict(action=action, card_id=cid, primary_name=primary, nickname=card["nickname"],
                remark=card["remark"], identity="same_account" if ids=={account} else "unverified",
                preserves_originals=True)
    basis = governance.digest([plan,pid,sorted(family),sorted(ids),account,card.get("person_id"),
                               card["source"]["updated_at"],crm._load(conn,primary)[1]])
    return plan,basis


def _apply_card(conn, plan):
    import json
    from .friend_card import _next_stamp
    cid = plan["card_id"]
    old, prev, image = conn.execute("""select person_id,updated_at,source_image_sha256
                                     from contact_friend_cards where card_id=?""",(cid,)).fetchone()
    new = None
    if plan["action"]=="bind_card":
        new = conn.execute("select id from people where name=?",(plan["primary_name"],)).fetchone()[0]
    stamp = _next_stamp(prev)
    conn.execute("update contact_friend_cards set person_id=?,updated_at=? where card_id=?", (new,stamp,cid))
    conn.execute("""insert into contact_friend_card_events
        (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
        values(?,?,'update',?,?,?,?)""",
        (cid,stamp,json.dumps(["person_id","manual_binding"]),json.dumps({"person_id":old}),
         json.dumps({"person_id":new}),image))
    return dict(action=plan["action"],card_id=cid,primary_name=plan["primary_name"],changed=True)


def preview_contact_link(db, data):
    from . import crm_review
    card_action = data.get("action") in ("bind_card","unbind_card")
    if set(data)!={"action","card_id" if card_action else "member_name","primary_name"}:
        raise ValueError("请指定操作、被合并人和主联系人。")
    path = Path(db).resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        if card_action:
            plan,fingerprint = _card_plan(conn,path,data["action"],data["card_id"],data["primary_name"])
        else:
            plan,fingerprint = _plan(conn,data["action"],data["member_name"],data["primary_name"])
    ref,expiry = crm_review._encode(path,_scope(path),{"items":[fingerprint]})
    return dict(**plan,preview_ref=ref,expires_at=expiry,written=0)


def link_contacts(db: Path | str, data: dict) -> dict:
    card_action = isinstance(data,dict) and data.get("action") in ("bind_card","unbind_card")
    allowed = {"action", "card_id" if card_action else "member_name", "primary_name", "confirmed", "confirmation_text", "preview_ref"}
    if (not isinstance(data, dict) or set(data) - allowed
            or data.get("confirmed") is not True or data.get("confirmation_text") != LINK_CONFIRM):
        raise ValueError("请先明确确认联系人合并或撤销合并操作。")
    action = data.get("action")
    member_name = str(data.get("member_name") or "").strip()
    primary_name = str(data.get("primary_name") or "").strip()
    if card_action and set(data)!=allowed:
        raise ValueError("请先预览资料卡关联及影响。")
    if not card_action and (action not in ("link","unlink") or not member_name):
        raise ValueError("请指定操作（link 或 unlink）及被合并的联系人名称。")
    if action == "link" and (not primary_name or member_name == primary_name):
        raise ValueError("合并时请提供两位不同的联系人名称。")
    path = Path(db).resolve()
    if not path.is_file():
        raise ValueError("资料库尚未初始化。")
    with connect(path) as conn:
        conn.execute("begin immediate")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='contact_links'").fetchone():
            raise ValueError("当前资料库结构不支持联系人合并。")
        if "preview_ref" in data:
            from . import crm_review
            token = crm_review._decode_token(path,_scope(path),data["preview_ref"])
            from .governance import digest
            receipt = digest(data["preview_ref"])
            if conn.execute("select 1 from crm22_receipts where session_scope=? and request_id=?",
                            (_scope(path),receipt)).fetchone():
                raise ValueError("该预览已使用，请重新预览。")
            if card_action:
                plan,basis = _card_plan(conn,path,action,data["card_id"],primary_name)
            else:
                _,basis = _plan(conn,action,member_name,primary_name)
            if token.get("items") != [basis]:
                raise ValueError("联系人或关联依据已变化，请重新预览。")
            conn.execute("""insert into crm22_receipts(session_scope,request_id,payload_digest,result_ref,recorded_at)
                            values(?,?,?,?,?)""",(_scope(path),receipt,basis,"{}",now_iso()))
            if card_action:
                return _apply_card(conn,plan)
        m_row = conn.execute("select id, name from people where name=?", (member_name,)).fetchone()
        if not m_row:
            raise ValueError(f"未找到联系人：{member_name}")
        member_id = int(m_row["id"])
        if action == "unlink":
            existing = conn.execute(
                """select l.primary_id, p.name as primary_name from contact_links l
                   join people p on p.id=l.primary_id where l.member_id=?""",
                (member_id,),
            ).fetchone()
            if not existing:
                return {"action": "unlink", "member_name": member_name, "primary_name": primary_name or None, "changed": False}
            if primary_name and existing["primary_name"] != primary_name:
                raise ValueError("指定的合并关系与当前记录不一致。")
            pid = int(existing["primary_id"])
            if conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone():
                conn.execute("delete from contact_link_confirmations where member_id=? and primary_id=?", (member_id, pid))
            conn.execute("delete from contact_links where member_id=? and primary_id=?", (member_id, pid))
            return {"action": "unlink", "member_name": member_name, "primary_name": existing["primary_name"], "changed": True}
        if member_name in UNASSIGNED or primary_name in UNASSIGNED:
            raise ValueError("公共标签不能整体合并。")
        from contextlib import closing
        from . import crm as _crm, direct as _direct
        if not _direct.acceptable(member_name) or not _direct.acceptable(primary_name):
            raise ValueError("仅支持合并有效的一对一私聊联系人，群聊或系统页不可合并。")
        active_token = _direct.ACTIVE.set(True)
        try:
            with closing(_direct.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as ro:
                ro.execute("pragma query_only=on")
                allowed_titles = {r[0] for r in ro.execute("select distinct title from allowed")}
                hidden = _crm.hidden_names(ro)
        finally:
            _direct.ACTIVE.reset(active_token)
        visible_titles = allowed_titles - hidden
        if member_name not in visible_titles or primary_name not in visible_titles:
            raise ValueError("仅支持合并当前可见的有效私聊联系人，群聊或已隐藏项不可合并。")
        p_row = conn.execute("select id, name from people where name=?", (primary_name,)).fetchone()
        if not p_row:
            raise ValueError(f"未找到主联系人：{primary_name}")
        primary_id = int(p_row["id"])
        if len(_accounts(conn, _family(conn,primary_id) | {member_id}))>1:
            raise ValueError("微信号冲突，请核对资料后再合并。")
        already = conn.execute("select primary_id from contact_links where member_id=?", (member_id,)).fetchone()
        if already and int(already["primary_id"]) == primary_id:
            _ensure_link_confirm_table(conn)
            conn.execute("""insert into contact_link_confirmations(member_id,primary_id,confirmed_at) values(?,?,?)
                on conflict(member_id) do update set primary_id=excluded.primary_id, confirmed_at=excluded.confirmed_at""",
                (member_id, primary_id, now_iso()))
            return {"action": "link", "member_name": member_name, "primary_name": primary_name, "changed": False}
        if conn.execute("select 1 from contact_links where member_id in (?,?) or primary_id=?",
                        (member_id, primary_id, member_id)).fetchone():
            raise ValueError("暂不支持多层合并，请先撤销原合并。")
        conn.execute("insert into contact_links values(?,?)", (member_id, primary_id))
        _ensure_link_confirm_table(conn)
        conn.execute("""insert into contact_link_confirmations(member_id,primary_id,confirmed_at) values(?,?,?)
            on conflict(member_id) do update set primary_id=excluded.primary_id, confirmed_at=excluded.confirmed_at""",
            (member_id, primary_id, now_iso()))
        return {"action": "link", "member_name": member_name, "primary_name": primary_name, "changed": True}


def _ensure_link_confirm_table(conn) -> None:
    conn.execute("""create table if not exists contact_link_confirmations(
        member_id integer primary key references contact_links(member_id) on delete cascade,
        primary_id integer not null,
        confirmed_at text not null
    )""")

def change(db: Path, data: dict) -> dict:
    if data.get("confirmed") is not True or data.get("source") != 0:
        raise ValueError("只可确认修改主库，历史库保持只读。")
    if not db.is_file():
        raise ValueError("主库尚未创建。")
    action = data.get("action")
    if action not in {"link", "unlink", "assign"}:
        raise ValueError("请选择合并、撤销合并或指定归属。")
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as chk:
        has_mig = chk.execute("select 1 from sqlite_master where type='table' and name='schema_migrations'").fetchone()
        ver_row = chk.execute("select max(version) from schema_migrations").fetchone() if has_mig else None
        ver = int(ver_row[0] or 0) if ver_row else 0
    if ver == 0 or ver >= SCHEMA_VERSION:
        init_db(db)
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as chk:
        if not chk.execute("select 1 from sqlite_master where type='table' and name='contact_links'").fetchone():
            raise ValueError("当前资料库结构不支持联系人合并，请先核对升级方式。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        row = conn.execute(
            """select c.*,p.name as owner from captures c join people p on p.id=c.person_id
               where c.id=?""", (int(data.get("id", -1)),)
        ).fetchone()
        if not row or row["person_id"] != data.get("owner_id"):
            raise ValueError("记录归属已变化，请刷新后再操作。")
        owner = row["person_id"]
        pending = row["source"].startswith("pending:")
        if data.get("pending") and not pending:
            rows = tuple(OCRObservation(*r) for r in conn.execute(
                """select text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,source
                   from ocr_observations where capture_id=? order by sequence""", (row["id"],)
            ))
            if row["corrected_text"] is not None or split_window(rows) or not uncertain_window(rows):
                raise ValueError("记录状态已变化，请刷新。")
            pending = True
        if action == "unlink":
            if conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone():
                conn.execute("delete from contact_link_confirmations where member_id=? and primary_id=?",
                             (owner, data.get("target_id")))
            if not conn.execute("delete from contact_links where member_id=? and primary_id=?",
                                (owner, data.get("target_id"))).rowcount:
                raise ValueError("合并状态已变化，请刷新。")
            return {"message": "已撤销合并，原始资料均已保留。"}
        target = tagged(str(data.get("name") or ""), str(data.get("label") or ""))
        if action == "link":
            if pending or row["owner"] in UNASSIGNED:
                raise ValueError("公共标签不能整体合并，请仅修改这一屏。")
            dest = conn.execute("select id from people where name=?", (target,)).fetchone()
            if not dest or dest[0] == owner:
                raise ValueError("请输入主库中另一位联系人的完整名称。")
            if conn.execute("select 1 from contact_links where member_id in (?,?) or primary_id=?",
                            (owner, dest[0], owner)).fetchone():
                raise ValueError("暂不支持多层合并，请先撤销原合并。")
            if len(_accounts(conn, _family(conn, dest[0]) | {owner}))>1:
                raise ValueError("微信号冲突，请先核对关联资料。")
            conn.execute("insert into contact_links values(?,?)", (owner, dest[0]))
            _ensure_link_confirm_table(conn)
            conn.execute("""insert into contact_link_confirmations(member_id,primary_id,confirmed_at) values(?,?,?)
                on conflict(member_id) do update set primary_id=excluded.primary_id, confirmed_at=excluded.confirmed_at""",
                (owner, dest[0], now_iso()))
            return {"message": "已合并显示，原始记录及备注未改写。"}
        new_id = _ensure_person(conn, target, now_iso())
        if new_id == owner and not pending:
            raise ValueError("请填写不同的名称或加上区分备注。")
        if conn.execute("select 1 from relation_events where capture_id=? and status='confirmed'",
                        (row["id"],)).fetchone():
            raise ValueError("此记录已有确认的关系事件，不能直接转移。")
        digest = row["text_hash"]
        if pending:
            body = str(data.get("body") or "").strip()
            if not body:
                raise ValueError("请只粘贴确认属于该会话的正文。")
            digest = _hash_text(body)
            conn.execute("delete from capture_signals where capture_id=?", (row["id"],))
            conn.execute("delete from relation_events where capture_id=? and status='candidate'", (row["id"],))
            for table in ("message_candidates", "participant_mentions"):
                conn.execute(f"update {table} set status='rejected' where capture_id=? and status='candidate'",
                             (row["id"],))
            conn.execute("""update captures set clean_text=?,corrected_text=?,source=? where id=?""",
                         (body, body, "verified:" + row["source"].removeprefix("pending:"), row["id"]))
            conn.execute("update perception_runs set status='completed',completed_at=? where capture_id=?",
                         (now_iso(), row["id"]))
            _insert_capture_signals(conn, row["id"], extract_signals(body))
            synthetic = conn.execute("""insert into ocr_observations
                (capture_id, sequence, text, source, created_at)
                select ?,coalesce(max(sequence),-1)+1,?,'manual-confirmation',?
                from ocr_observations where capture_id=?""",
                (row["id"], body, now_iso(), row["id"])).lastrowid
            conn.execute("""insert into message_candidates
                (capture_id,observation_id,message_text,status,evidence_excerpt,created_at,updated_at)
                values(?,?,?,'confirmed',?,?,?)""", (row["id"], synthetic, body, body, now_iso(), now_iso()))
            conn.execute("""insert or ignore into relation_events
                (capture_id,person_id,event_type,confidence,status,evidence_excerpt,occurred_at,created_at,updated_at)
                select capture_id,?,kind,.5,'candidate',phrase,?,?,? from capture_signals where capture_id=?""",
                         (new_id, row["captured_at"], now_iso(), now_iso(), row["id"]))
        if conn.execute("select 1 from captures where person_id=? and text_hash=? and id!=?", (new_id,digest,row["id"])).fetchone():
            digest = _hash_text(f"assigned|{row['id']}|{digest}")
        _remember_legacy_clocks(conn, owner, new_id)
        conn.execute("update captures set person_id=?,text_hash=? where id=?", (new_id,digest,row["id"]))
        conn.execute("update relation_events set person_id=? where capture_id=?", (new_id,row["id"]))
        messages.refresh(conn, row["id"])
        for person_id in {owner, new_id}:
            _refresh_clock(conn, person_id)
        return {"message": "已更新这一屏的会话归属，其他记录不变。"}
