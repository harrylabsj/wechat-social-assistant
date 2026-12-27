"""Conversation-only adapter. WorkBuddy owns the user interaction and scheduling."""
from __future__ import annotations

from contextlib import closing
from contextvars import ContextVar
import secrets
from pathlib import Path
import sqlite3
from . import direct

from . import collaboration, local_model, outreach, retention, watch_service
from .library import Library
from .privacy import redact_payload
from .service import RelationshipService, SHARED

OPERATIONS = (*SHARED, "secretary", "refresh_index", "save_ai_insight", "save_business_report", "preview_workspace", "apply_workspace", "query_crm", "get_contact_profile", "update_contact_profiles", "scan_crm_tasks",
             "set_contact_visibility", "list_hidden_contacts", "preview_contact_link", "link_contacts", "list_contact_links",
             "daily_followup_digest", "maintenance_due",
             "list_crm_suggestions", "preview_crm_changes", "apply_crm_changes", "recent_messages", "recent_captures", "search_messages", "search_contacts", "search_transcripts",
              "get_reminder", "list_drafts", "update_draft", "review_draft", "retention_preview",
              "add_transcript", "feedback",
              "preview_friend_card", "import_friend_card", "list_friend_cards", "get_friend_card", "update_friend_card")
WRITER = "workbuddy-writer"
_PROCESS_SESSION_SCOPE = "process:" + secrets.token_hex(16)
SESSION_SCOPE = ContextVar("workbuddy_session_scope", default=_PROCESS_SESSION_SCOPE)

CONFIRM_REVIEW = "prepare workbuddy review"


def _confirm(payload, phrase):
    if payload.pop("confirmed", None) is not True or payload.pop("confirmation_text", None) != phrase:
        raise ValueError("需要用户明确同意当前变更。")


def _search(db, operation, payload):
    from . import timeline
    from .privacy import redact_text
    query = payload.get("query")
    page = payload.get("page", 1)
    allowed = {"query","page"}
    if operation=="search_messages":
        allowed.update(("since","until"))
    if (set(payload) - allowed or not isinstance(query,str) or not query.strip()
            or len(query)>120 or type(page) is not int or not 1<=page<=100000):
        raise ValueError("请输入明确的查询词，页码从 1 开始。")
    from .timefmt import parse_datetime
    bounds = {}
    conditions = []
    for field, op in (("since",">="),("until","<=")):
        if field in payload:
            value = payload[field]
            if not isinstance(value,str) or len(value)>40:
                raise ValueError("请使用 ISO 格式的采集时间。")
            bounds[field] = parse_datetime(value)
            conditions.append(f" and julianday(c.captured_at){op}julianday(?)")
    if len(bounds)==2 and bounds["since"]>bounds["until"]:
        raise ValueError("起始时间不能晚于结束时间。")
    window = "".join(conditions)
    stamps = tuple(dt.isoformat() for dt in bounds.values())
    if not db.is_file():
        return dict(items=[], total=0, page=page, more=False)
    key = timeline.normalized(query)
    start = (page-1)*5
    hits = []
    unreturned = 0
    with closing(direct.connect(db.as_uri()+"?mode=ro", uri=True)) as conn:
        from . import crm, group_friends
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        hidden = crm.hidden_names(conn)
        group_map = group_friends.group_source_map(conn)
        if operation == "search_contacts":
            for title, last in conn.execute("""select title,max(captured_at) from allowed
                    join captures on cid=id group by title order by 2 desc"""):
                if title in hidden:
                    continue
                if key in timeline.normalized(title):
                    hits.append(dict(name=title, captured_at=last))
        else:
            def add(item):
                if item["name"] in hidden:
                    return
                body = item.pop("body")
                if zone == "消息":
                    from .timeline import filter_file_fragment_lines, is_file_bubble_body
                    body = filter_file_fragment_lines(body)
                    if is_file_bubble_body(body):
                        return
                gname = group_map.get(item.get("capture_id"))
                if not any(key in timeline.normalized(f) for f in (body, item["name"], item["speaker"], gname or "")):
                    return
                body = redact_text(body)
                pos = max(0,body.casefold().find(query.strip().casefold())-42)
                from .speech_time import annotate, group_mark, estimate_frame
                if gname and not item.get("message_at"):
                    anchor, marker = group_mark(body,item["captured_at"])
                    if marker:
                        item.update(time_anchor=anchor[0] if anchor else None,time_basis=anchor[1] if anchor else "unknown",anchor_raw=marker)
                hit = dict(item, excerpt=body[pos:pos+180])
                if "date_source" not in hit:
                    annotate(hit)
                if gname:
                    estimate_frame([hit],hit["captured_at"])
                if gname:
                    hit["group_name"] = gname
                hits.append(hit)

            zone = "消息" if operation=="search_messages" else "正文"
            from . import directory_index
            has_frames = zone=="消息" and conn.execute(
                "select 1 from main.captures c join allowed a on c.id=a.cid "
                "where c.source in ('watch','workbuddy-watch','ocr','reprocess') limit 1").fetchone()
            # A mixed stream must merge inferred and archived matches before slicing.
            # Fully indexed histories can seek directly to any result page.
            seek = start if not has_frames and not group_map else 0
            indexed = directory_index.find(conn,key,start+5-seek,seek) if zone=="消息" and not bounds else None
            if indexed is not None:
                docids,count = indexed
                unreturned = count-len(docids)
                start -= seek
                window += " and d.id in ("+",".join(str(int(i)) for i in docids or [-1])+")"
            seen_group_cids = set()
            for cid,stamp,name,body,speaker,when,original in conn.execute("""
                    select c.id,c.captured_at,a.title,d.body,d.speaker,d.message_at,d.stamp
                    from library_documents d join captures c on c.id=d.capture_id
                    join allowed a on a.cid=c.id where """+("+" if indexed is not None else "")+"""d.zone=?
                    and not exists(select 1 from library_dirty where capture_id=c.id)"""+window, (zone,*stamps)):
                seen_group_cids.add(cid)
                add(dict(capture_id=cid,captured_at=stamp,name=name,body=body,
                         speaker=speaker,message_at=when,original_stamp=original,inferred=False))
            if zone == "消息":
                from . import frame_index
                if has_frames:
                    prepared = None if bounds else frame_index.candidates(conn,key,group_map)
                    for item in timeline.reconstruct(conn,prepared=prepared,**bounds):
                        add(item)
                if group_map:
                    if indexed is not None:
                        window = ""
                        seen_group_cids.update(r[0] for r in conn.execute("""select g.capture_id
                            from capture_group_sources g join allowed a on a.cid=g.capture_id
                            where exists(select 1 from library_documents m
                            where m.capture_id=g.capture_id and m.zone='消息')"""))
                    for cid,stamp,name,body,speaker,when in conn.execute("""
                            select c.id,c.captured_at,a.title,d.body,d.speaker,d.message_at
                            from library_documents d join captures c on c.id=d.capture_id
                            join allowed a on a.cid=c.id
                            join capture_group_sources g on g.capture_id=c.id
                            where d.zone='正文'
                            and not exists(select 1 from library_dirty where capture_id=c.id)"""+window, stamps):
                        if cid not in seen_group_cids:
                            add(dict(capture_id=cid,captured_at=stamp,name=name,body=body,
                                     speaker=speaker or name,message_at=when,inferred=False))
            hits.sort(key=lambda x:(x["message_at"] or x.get("time_anchor") or x["captured_at"],
                                    x["capture_id"]),reverse=True)
    return dict(items=hits[start:start+5], total=len(hits)+unreturned, page=page, more=page*5<len(hits)+unreturned)


def _recent_captures(db, payload):
    """Look back one elapsed hour using acquisition time, never the OCR message clock."""
    from datetime import datetime, timedelta, timezone
    from .privacy import redact_text

    page = payload.get("page", 1)
    summary = payload.get("summary_only", False)
    if (set(payload) - {"page", "summary_only"} or type(page) is not int
            or not 1 <= page <= 100000 or type(summary) is not bool):
        raise ValueError("最近一小时查询仅接受正整数 page 和布尔值 summary_only。")
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(hours=1)
    bounds = (start.isoformat(), end.isoformat())
    # Only the reviewed projection can supply text. Never fall back to raw window OCR.
    window = """
        from captures c join people p on p.id=c.person_id
        left join library_documents d on d.capture_id=c.id and d.zone='正文'
        where c.source in ('workbuddy-watch','verified:workbuddy-watch','pending:workbuddy-watch')
          and julianday(c.captured_at) between julianday(?) and julianday(?)
    """
    readable = """c.source != 'pending:workbuddy-watch' and length(trim(d.body)) > 0
        and not exists (select 1 from library_dirty x where x.capture_id=c.id)
        and not exists (select 1 from library_documents x
                        where x.capture_id=c.id and x.zone='待确认')"""
    with closing(direct.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        total, available, pending = conn.execute(f"""
            select count(*), count(case when {readable} then 1 end),
                   count(case when c.source='pending:workbuddy-watch' or exists
                     (select 1 from library_documents x where x.capture_id=c.id and x.zone='待确认')
                     then 1 end)
            {window}""", bounds).fetchone()
        result = dict(start=start.astimezone().isoformat(), end=end.astimezone().isoformat(),
                      total=total, available=available, pending=pending, other=total-available-pending)
        if summary:
            return result
        offset = (page - 1) * 5
        rows = conn.execute(f"""
            select c.id,c.captured_at,coalesce(nullif(d.title,''),p.name),d.body
            {window}
              and {readable}
            order by julianday(c.captured_at) desc,c.id desc limit 5 offset ?
            """, (*bounds, offset))
        items = [dict(capture_id=cid, captured_at=at, name=name[:80],
                      excerpt=redact_text(body.strip())[:180]) for cid, at, name, body in rows]
        return dict(result, page=page, items=items, more=offset+len(items)<available)


def _drafts(db, data):
    if set(data)-{"name","status","page"} or data.get("status","draft") not in outreach.STATUSES:
        raise ValueError("草稿查询参数无效。")
    page=data.get("page",1)
    name=data.get("name","")
    if type(page) is not int or not 1<=page<=100000 or not isinstance(name,str):
        raise ValueError("草稿查询参数无效。")
    if not db.is_file():
        return {"items":[],"more":False}
    with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        c.row_factory=sqlite3.Row
        c.execute("pragma trusted_schema=off")
        rows=c.execute("""select id,person_name,draft_text,status,updated_at from outreach_drafts
            where status=? and (?='' or person_name=?) order by updated_at desc,id desc limit 6 offset ?""",
            (data.get("status","draft"),name,name,(page-1)*5)).fetchall()
    return dict(items=[dict(r) for r in rows[:5]],more=len(rows)>5)


def _writer_review(service, data):
    """One user-authorized review request; only a generated result may be submitted."""
    _confirm(data,CONFIRM_REVIEW)
    if set(data)-{"name","request_id","context_key","tone","provider"} or not {"name","request_id","context_key"} <= set(data):
        raise ValueError("请先核对联系人和跟进依据。")
    worker=RelationshipService(service.db,WRITER)
    approved=dict(confirmed=True,confirmation_text=collaboration.CONFIRM)
    plan=worker.call("prepare_followup",{k:v for k,v in data.items() if k in ("name","tone","provider")})
    if plan["context_key"]!=data["context_key"]:
        raise ValueError("跟进依据已变化，请重新预览。")
    job=service.call("update_handoff",dict(approved,action="create",assignee=WRITER,
                name=data["name"],request_id=data["request_id"],context_key=plan["context_key"]))
    if job["state"]=="assigned":
        job=worker.call("update_handoff",dict(approved,action="claim",job_id=job["id"],revision=job["revision"]))
    if job["state"]=="claimed":
        job=worker.call("update_handoff",dict(approved,action="submit",job_id=job["id"],
                        revision=job["revision"],draft=plan["draft"]))
        return dict(job=job,draft=plan["draft"],provider=plan["provider"],
                    fallback_reason=plan.get("fallback_reason"),requires_review=True)
    # Retrying a finished action must never display a newly generated draft as the submitted one.
    return dict(job=job,replayed=True,requires_review=job["state"]=="submitted")


def call(db, operation, args):
    token = direct.ACTIVE.set(True)
    try:
        return _dispatch(db, operation, args)
    finally:
        direct.ACTIVE.reset(token)


def _dispatch(db, operation, args):
    if operation not in OPERATIONS or not isinstance(args,dict):
        raise ValueError("不支持的 WorkBuddy 操作。")
    db=Path(db).resolve()
    service=RelationshipService(db,"workbuddy")
    data=args.copy()
    if {"db_path","db","agent","agent_id","requester","url","command","path","session_scope"}.intersection(data):
        raise ValueError("资料库、执行程序和 Agent 身份由本机绑定。")
    direct.guard(db, operation, data)
    if operation == "save_ai_insight":
        from . import ai_review
        _confirm(data,"save workbuddy insight")
        return ai_review.save(db,data)
    if operation == "refresh_index":
        from . import frame_index
        _confirm(data,"refresh local index")
        if data:
            raise ValueError("更新索引不接受额外参数。")
        return frame_index.refresh(db)
    if operation == "save_business_report":
        from . import business_report
        _confirm(data,"save business report")
        return business_report.save(db,data)
    if operation == "secretary":
        from . import secretary
        return redact_payload(secretary.query(db,data))
    if operation in ("preview_workspace","apply_workspace"):
        from . import governance
        if operation=="apply_workspace":
            _confirm(data,governance.CONFIRM)
        return redact_payload(governance.review(db,data,apply=operation=="apply_workspace"))
    if operation in ("prepare_followup", "review_draft") and isinstance(data.get("name"),str) and db.is_file():
        from .contact_directory import read_directory
        card = read_directory(db, name=data["name"])["contact"]
        if card and any(t["status"] == "open" and (
                t.get("group_name") or t.get("review_warning") or
                (t.get("lifecycle_hint") or {}).get("action") in
                ("suggest_complete","suggest_cancel","suggest_reschedule","suggest_recheck"))
                for t in card["tasks"]):
            raise ValueError("有待核对的履约线索或群聊事项，请先核实再生成跟进草稿。")
    if operation in ("preview_friend_card", "import_friend_card", "list_friend_cards", "get_friend_card", "update_friend_card"):
        from . import friend_card, crm_review
        card_scope = "friend-card:" + SESSION_SCOPE.get()
        if operation == "preview_friend_card":
            if set(data) != {"image_file"}:
                raise ValueError("资料卡预览只接受 image_file。")
            result = friend_card.parse_friend_profile_image(data["image_file"])
            digest = friend_card.preview_digest(db, result)
            result["preview_ref"], result["expires_at"] = crm_review._encode(db, card_scope, {"items": [digest]})
            image_sha = result.pop("_image_sha256", None)
            fname = result.pop("_image_name", "")
            result.pop("_avatar_geom", None)
            result["source_image_name"] = fname
            result["image_sha256"] = image_sha
        elif operation == "import_friend_card":
            if set(data) != {"image_file", "preview_ref", "confirmed", "confirmation_text"}:
                raise ValueError("资料卡导入参数不正确。")
            _confirm(data, friend_card.IMPORT_CONFIRM)
            review = crm_review._decode_token(db, card_scope, data["preview_ref"])
            result = friend_card.import_friend_card(
                db, image_file=data["image_file"], expected_digest=review["items"][0],
                confirmed=True, confirmation_text=friend_card.IMPORT_CONFIRM)
        elif operation == "list_friend_cards":
            allowed_keys = {"query", "region", "tag", "page", "page_size"}
            if set(data) - allowed_keys:
                raise ValueError("资料卡列表筛选参数不正确。")
            result = friend_card.list_friend_cards(db, **data)
        elif operation == "update_friend_card":
            allowed_keys = {"card_id", "patch", "expected_updated_at", "summary_source", "summary_basis",
                            "confirmed", "confirmation_text"}
            if set(data) - allowed_keys or not {"card_id", "patch", "confirmed", "confirmation_text"} <= set(data):
                raise ValueError("资料卡更新参数不正确。")
            if not data.get("expected_updated_at"):
                raise ValueError("请先读取资料卡并提供 source.updated_at。")
            _confirm(data, friend_card.UPDATE_CONFIRM)
            result = friend_card.update_friend_card(
                db, card_id=data["card_id"], patch=data["patch"],
                expected_updated_at=data.get("expected_updated_at"),
                summary_source=data.get("summary_source"), summary_basis=data.get("summary_basis"),
                confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM)
        else:
            allowed_keys = {"card_id", "wechat_id", "query", "with_history"}
            if set(data) - allowed_keys:
                raise ValueError("资料卡查询参数不正确。")
            result = friend_card.get_friend_card(db, **data)
    elif operation in ("list_crm_suggestions", "preview_crm_changes", "apply_crm_changes"):
        from . import crm_review
        if operation == "list_crm_suggestions":
            result = crm_review.list_suggestions(db, data)
        elif operation == "preview_crm_changes":
            result = crm_review.preview(db, data)
        else:
            _confirm(data, crm_review.APPLY_CONFIRM)
            result = crm_review.apply(db, data)
    elif operation in ("daily_followup_digest", "maintenance_due"):
        from . import maintenance
        result = maintenance.daily_followup_digest(db, data) if operation == "daily_followup_digest" else maintenance.maintenance_due(db, data)
    elif operation=="preview_contact_link":
        from . import identity
        result = identity.preview_contact_link(db, data)
    elif operation in ("link_contacts", "list_contact_links"):
        from . import identity
        result = identity.link_contacts(db, data) if operation == "link_contacts" else identity.list_contact_links(db, data)
    elif operation in ("query_crm","get_contact_profile","update_contact_profiles","scan_crm_tasks",
                       "set_contact_visibility","list_hidden_contacts"):
        from . import crm
        if operation == "scan_crm_tasks":
            _confirm(data,"extract private tasks")
            if data:
                raise ValueError("扫描不接受额外参数。")
            result=crm.scan(db)
        else:
            result={"query_crm":crm.query, "get_contact_profile":crm.get,
                    "update_contact_profiles":crm.update,
                    "set_contact_visibility":crm.set_contact_visibility,
                    "list_hidden_contacts":crm.list_hidden_contacts}[operation](db,data)
    elif operation == "recent_messages":
        from .timeline import recent
        result = recent(db,data)
    elif operation in ("search_messages","search_contacts","search_transcripts"):
        result=_search(db,operation,data)
    elif operation=="recent_captures":
        result=_recent_captures(db,data)
    elif operation=="get_reminder":
        if data:
            raise ValueError("提示无需参数。")
        # A scheduled check must not send evidence, drafts or names to the host.
        return {"message":"到了查看微信关系简报的时间。回复“查看今日简报”即可查看。"}
    elif operation=="list_drafts":
        result=_drafts(db,data)
    elif operation=="update_draft":
        _confirm(data,outreach.UPDATE_CONFIRMATION_TEXT)
        if set(data)-{"draft_id","action","draft_text"} or data.get("action") not in ("edit","approve","dismiss") or type(data.get("draft_id")) is not int:
            raise ValueError("只能编辑、批准或忽略草稿。")
        if data["action"]=="edit":
            data["draft_text"]=local_model.check_text(data.get("draft_text"))
        elif "draft_text" in data:
            raise ValueError("请单独确认编辑。")
        updated=outreach.update_outreach_draft(db,**data,confirmed=True,confirmation_text=outreach.UPDATE_CONFIRMATION_TEXT)
        result=dict(id=updated.id,status=updated.status,sent=False)
    elif operation=="review_draft":
        result=_writer_review(service,data)
    elif operation=="retention_preview":
        if data:
            raise ValueError("仅允许预览当前清理策略。")
        return retention.sweep(db,watch_service._policy(db)["retention_days"])
    elif operation=="add_transcript":
        _confirm(data,"save provided transcript")
        if set(data)-{"name","content","message_at","label","distinct"} or not isinstance(data.get("name"),str):
            raise ValueError("请提供联系人和本人选择的文字。")
        result=Library(db).accept(dict(data,kind="text"))
    elif operation=="feedback":
        from .feedback import record_feedback
        _confirm(data,"record local feedback")
        if data.get("action") in ("confirm_message_time","clear_message_time"):
            from .speech_time import correct
            return correct(db,data)
        if set(data)-{"person_name","action","until_at","contacted_on"} or not all(isinstance(data.get(k),str) for k in ("person_name","action")):
            raise ValueError("联系人反馈参数无效。")
        if data["action"]=="contacted":
            from datetime import date
            day=data.pop("contacted_on",None)
            if not isinstance(day,str) or len(day)!=10 or date.fromisoformat(day).isoformat()!=day or date.fromisoformat(day)>date.today():
                raise ValueError("请确认不晚于今天的联系日期 YYYY-MM-DD。")
            data["note"]=day
        if "contacted_on" in data or ("until_at" in data and data["action"]!="snooze"):
            raise ValueError("日期参数与当前反馈不匹配。")
        if data["action"] in ("contacted","clear_contacted"):
            from .contact_directory import read_directory
            visible = read_directory(db,name=data["person_name"])["contact"]
            if not visible or (data["action"]=="contacted" and (visible["identity_warning"] or visible["alias_candidates"])):
                raise ValueError("请先核对联系人身份。")
        entry=record_feedback(db,**data)
        return {"id":entry.id,"action":entry.action,"until_at":entry.until_at}
    else:
        if operation=="watch_config" and "brief_at" in data:
            raise ValueError("请在 WorkBuddy 的定时任务中调整提醒，不修改菜单栏时间。")
        if operation=="update_handoff" and data.get("assignee")==WRITER:
            raise ValueError("本机撰稿请使用 review_draft。")
        if operation == "list_commitments" and db.is_file():
            from . import commitments
            from .contact_directory import read_directory
            if set(data)-{"status","query","page"}:
                raise ValueError("未知的待办筛选字段。")
            tasks = {t["task_id"]: t for t in read_directory(db)["crm"]["tasks"]}
            result=commitments.list_tasks(db,projections=tasks,**data)
        else:
            result=service.call(operation,data)
        if operation == "list_commitments" and result.get("items"):
            for item in result["items"]:
                task = tasks.get(item["id"])
                if task:
                    for field in ("commitment_kind", "commitment_label", "suggested_actor", "due_basis",
                                  "lifecycle_hint", "group_name", "review_warning"):
                        if field in task:
                            item[field] = task[field]
                    if task.get("group_name") or task.get("review_warning") or (
                            task.get("lifecycle_hint") and task["lifecycle_hint"]["action"] != "suggest_complete"):
                        item["hint"] = None
        if operation=="get_daily_brief" and db.is_file():
            from .contact_directory import read_directory
            from . import secretary
            from datetime import datetime
            clock=datetime.now().astimezone()
            directory=read_directory(db,maintenance_at=clock,full=True)
            visible=directory["crm"]["tasks"]
            result["morning"]=secretary.query(db,{"view":"morning"},now=clock,directory=directory)
            result["counts"]["review"]=sum(t["status"]=="candidate" for t in visible if not t.get("group_name"))
            result["counts"]["waiting"]+=sum(t["status"]=="waiting" for t in visible)
        if operation in watch_service.TOOLS:
            for key in ("database","captures_dir","pid","brief_at"):
                result.pop(key,None)
            result["reminder_channel"]="workbuddy"
        if operation=="list_handoffs":
            result["items"]=result["items"][:10]
    return redact_payload(result)
