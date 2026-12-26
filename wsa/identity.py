"""Explicit, reversible identity links and single-capture assignment."""
from __future__ import annotations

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
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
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
    items = [{"member_name": m, "primary_name": p, "confirmed_at": at} for m, p, at in rows]
    return {"items": items, "total": len(items)}


def link_contacts(db: Path | str, data: dict) -> dict:
    allowed = {"action", "member_name", "primary_name", "confirmed", "confirmation_text"}
    if (not isinstance(data, dict) or set(data) - allowed
            or data.get("confirmed") is not True or data.get("confirmation_text") != LINK_CONFIRM):
        raise ValueError("请先明确确认联系人合并或撤销合并操作。")
    action = data.get("action")
    member_name = str(data.get("member_name") or "").strip()
    primary_name = str(data.get("primary_name") or "").strip()
    if action not in {"link", "unlink"} or not member_name:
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
        if any(r[1] == "wechat_id" for r in conn.execute("pragma table_info(people)")):
            identifiers = {row[0].strip().casefold() for row in conn.execute(
                "select wechat_id from people where id in (?,?) or id in "
                "(select member_id from contact_links where primary_id=?)",
                (member_id,primary_id,primary_id)) if row[0] and row[0].strip()}
            if len(identifiers) > 1:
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
