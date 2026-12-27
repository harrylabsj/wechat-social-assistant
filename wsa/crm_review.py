"""Reviewed CRM preview / apply / suggestion listing and idempotent receipts.

preview_crm_changes is read-only on the database: its snapshot travels in an
HMAC-signed, expiring token bound to the trusted session scope. Signing key is
a random 0600 local file beside the DB, never written to the user database.
apply_crm_changes re-verifies visibility, versions and evidence inside one
transaction and records receipts for cross-process idempotency.
"""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from . import commitments, crm, crm22, direct, profile_advisor
from .store import connect, now_iso

APPLY_CONFIRM = "apply reviewed crm changes"
TTL_SECONDS = 600
PAGE_SIZE = 20


class ReviewError(ValueError):
    def __init__(self, code: str, message: str, written: int = 0):
        super().__init__(message)
        self.code = code
        self.written = written


def _scope(db) -> str:
    from . import workbuddy
    bound = workbuddy.SESSION_SCOPE.get()
    if bound:
        return bound
    raw = "direct\0" + str(Path(db).resolve())
    return hashlib.sha256(raw.encode()).hexdigest()


def _ro_conn(db):
    path = Path(db).resolve()
    conn = direct.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma query_only=on")
    conn.execute("begin")
    return conn


def _signing_key(db, create=False) -> bytes:
    path = Path(db).resolve().parent / ".crm22-preview.key"
    if path.is_symlink():
        raise ReviewError("FORBIDDEN", "预览密钥路径异常。")
    if not path.exists():
        if not create:
            raise ReviewError("INVALID", "预览引用不存在或已失效。")
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(secrets.token_bytes(32))
    raw = path.read_bytes()
    if len(raw) < 32:
        raise ReviewError("INVALID", "预览密钥无效。")
    return raw


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _decode_token(db, scope: str, token: str) -> dict:
    if not isinstance(token, str) or not token.startswith("pv1.") or len(token) > 120000:
        raise ReviewError("INVALID", "预览引用格式不正确。")
    parts = token.split(".")
    if len(parts) != 3:
        raise ReviewError("INVALID", "预览引用格式不正确。")
    try:
        raw = _b64d(parts[1])
        sig = _b64d(parts[2])
    except Exception as exc:
        raise ReviewError("INVALID", "预览引用格式不正确。") from exc
    expected = hmac.new(_signing_key(db, create=False), raw, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        raise ReviewError("INVALID", "预览签名无效。")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ReviewError("INVALID", "预览内容损坏。") from exc
    if not isinstance(body, dict) or body.get("v") != 1 or body.get("scope") != scope:
        raise ReviewError("PREVIEW_EXPIRED", "预览会话已变更，请重新预览。")
    if int(body.get("exp", 0)) < int(time.time()):
        raise ReviewError("PREVIEW_EXPIRED", "预览已过期，请重新核对后再确认。")
    if not isinstance(body.get("items"), list):
        raise ReviewError("INVALID", "预览内容无效。")
    return body


def _encode(db, scope: str, payload: dict) -> tuple[str, str]:
    expires = datetime.now().astimezone() + timedelta(seconds=TTL_SECONDS)
    body = dict(payload, v=1, scope=scope, exp=int(expires.timestamp()), nonce=secrets.token_hex(12))
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    sig = hmac.new(_signing_key(db, create=True), raw, hashlib.sha256).digest()
    return "pv1." + _b64e(raw) + "." + _b64e(sig), expires.isoformat(timespec="seconds")


def _contacts_and_maps(db):
    from .contact_directory import read_directory
    cards = read_directory(db)["crm"]["contacts"]
    return _maps(cards)


def _maps(cards):
    ref_map, name_map = {}, {}
    for c in cards:
        name_map[c["name"]] = c
        ref_map[profile_advisor.person_ref(c["name"])] = c
    return cards, ref_map, name_map


def _profile_roster(db):
    # Manual edits and undo need current visibility, identity and card defaults,
    # but not the message history of every unrelated contact.
    from .contact_directory import Catalog
    catalog = Catalog(db, datetime.now().astimezone())
    return _maps(catalog.listing["crm"]["contacts"]), crm._card_defaults_map(catalog.prepared[1])


def _resolve_name(item, ref_map, name_map):
    pref = item.get("person_ref")
    name = item.get("name")
    card = None
    if isinstance(pref, str) and pref:
        card = ref_map.get(pref) or name_map.get(pref)
    elif isinstance(name, str) and name:
        card = name_map.get(name)
    if card is None:
        raise ReviewError("NOT_VISIBLE", "对象当前不可访问。")
    return card["name"], card


def list_suggestions(db, args):
    if not isinstance(args, dict) or set(args) - {"person_ref", "name", "page"}:
        raise ValueError("不支持的建议查询参数。")
    page = args.get("page", 1)
    if type(page) is not int or page < 1:
        raise ValueError("页码必须是正整数。")
    if ("person_ref" in args and not isinstance(args["person_ref"], str)) or (
            "name" in args and not isinstance(args["name"], str)):
        raise ValueError("联系人引用格式不正确。")
    cards, ref_map, name_map = _contacts_and_maps(db)
    pref = args.get("person_ref")
    if pref:
        card = ref_map.get(pref) or name_map.get(pref)
        cards = [card] if card else []
    elif args.get("name"):
        card = name_map.get(args["name"])
        cards = [card] if card else []
    with closing(_ro_conn(db)) as conn:
        items = profile_advisor.directory_suggestions(db, conn=conn, cards=cards)
    items = [{k: v for k, v in s.items() if k != "all_evidence_ids"} for s in items]
    total = len(items)
    start = (page - 1) * PAGE_SIZE
    prov = (os.environ.get("WSA_EXTRACT_PROVIDER") or "rules").strip()
    model_info = dict(provider=prov if prov in ("rules", "ollama") else "rules",
                      fallback=any(s.get("model_code") == "MODEL_FALLBACK" for s in items),
                      model_code="MODEL_FALLBACK" if any(s.get("model_code") == "MODEL_FALLBACK" for s in items) else None)
    return dict(items=items[start:start + PAGE_SIZE], total=total, page=page,
                more=start + PAGE_SIZE < total, page_size=PAGE_SIZE, model=model_info)


def _latest_undo(conn, name, undo_event_id=None, *, current=None):
    if undo_event_id is not None:
        row = conn.execute("select id,before_json,after_json from contact_profile_events where person_name=? and id=?",
                           (name, undo_event_id)).fetchone()
    else:
        row = conn.execute("select id,before_json,after_json from contact_profile_events where person_name=? order by id desc limit 1",
                           (name,)).fetchone()
    if not row:
        raise ReviewError("STALE", "没有可撤销的档案变更记录。")
    old, after = json.loads(row["before_json"]), json.loads(row["after_json"])
    if current is None:
        current, _, _ = crm._load(conn, name)
    changes = {}
    for k, after_val in after.items():
        if k in (*crm.FIELDS, "tags"):
            cur_val = current.get(k) or ""
            expected = after_val or ""
            if cur_val != expected:
                raise ReviewError("STALE", "该字段后续已被修改，不覆盖后续编辑。")
            changes[k] = old.get(k) or ""
    return changes, int(row["id"])


def preview(db, args):
    if not isinstance(args, dict) or set(args) - {"items"} or not isinstance(args.get("items"), list):
        raise ValueError("预览只接受 items 列表。")
    raw_items = args["items"]
    if not 1 <= len(raw_items) <= 30:
        raise ValueError("每次预览需 1 至 30 项变更。")

    if not all(isinstance(item, dict) for item in raw_items):
        raise ValueError("预览项格式不正确。")
    needs_evidence = any({"task_id","candidate_ref","suggestion_id"} & item.keys() for item in raw_items)
    if needs_evidence:
        all_cards, ref_map, name_map = _contacts_and_maps(db)
        defaults = None
    else:
        (all_cards, ref_map, name_map), defaults = _profile_roster(db)
    scope = _scope(db)
    task_map = {t["task_id"]: t for c in all_cards for t in c.get("tasks", ())}
    reviewed_tasks = set()
    profile_keys = set()
    seen_ids = set()
    token_items = []
    response_items = []

    with closing(_ro_conn(db)) as conn:
        sugg_map = {}
        if any("suggestion_id" in item for item in raw_items):
            full_suggestions = profile_advisor.directory_suggestions(db, conn=conn, cards=all_cards)
            sugg_map = {s["suggestion_id"]: s for s in full_suggestions}
        profiles = {}
        for idx, raw in enumerate(raw_items):
            item_id = raw.get("item_id", f"i{idx + 1}")
            if not isinstance(item_id, str) or not 1 <= len(item_id) <= 64 or item_id in seen_ids:
                raise ValueError("item_id 缺失、重复或格式不正确。")
            seen_ids.add(item_id)

            if "task_id" in raw:
                tid = raw.get("task_id")
                if type(tid) is not int or tid not in task_map:
                    raise ReviewError("NOT_VISIBLE", "待办当前不可见。")
                if tid in reviewed_tasks:
                    raise ValueError("同一批次不能对同一待办执行多次操作。")
                reviewed_tasks.add(tid)
                task = task_map[tid]
                hint = None
                if "hint_ref" in raw:
                    if set(raw) - {"item_id","task_id","revision","hint_ref"}:
                        raise ValueError("履约线索不能与手动修改混用。")
                    from .fulfillment import review_change
                    change = review_change(task, raw["hint_ref"])
                    hint = task["lifecycle_hint"]
                    raw = dict(raw, **change)
                    raw.pop("hint_ref")
                allowed_keys = {"item_id", "task_id", "revision", "action", "actor", "due", "title", "progress_status", "progress_note"}
                if set(raw) - allowed_keys:
                    raise ValueError("待办预览项包含不支持的字段。")
                task_id, revision, action = raw["task_id"], raw.get("revision"), raw.get("action")
                if type(task_id) is not int or type(revision) is not int or action not in (*commitments.TRANSITIONS, "update"):
                    raise ValueError("待办编号、版本或操作无效。")
                row = conn.execute("select id,revision,status,title,due,actor from commitments where id=?",
                                   (task_id,)).fetchone()
                if not row or row["revision"] != revision:
                    raise ReviewError("STALE", "待办已变化，请重新预览。")
                derived = commitments.projected_transition(task,action)
                if action != "update" and row["status"] not in commitments.TRANSITIONS[action][0] and not derived:
                    raise ReviewError("STALE", "当前待办状态不允许该操作。")
                if action == "update" and row["status"] not in ("candidate", "open"):
                    raise ReviewError("STALE", "只能修改未完成的待办。")
                p_status, p_note = commitments.normalize_progress(
                    raw.get("progress_status") if "progress_status" in raw else None,
                    raw.get("progress_note") if "progress_note" in raw else None,
                )
                prev_prog = commitments.load_progress_map(conn).get(int(task_id), {})
                new_actor, new_due, new_title = row["actor"], row["due"], row["title"]
                if derived:
                    new_actor = "unknown" if action=="reopen" else task["suggested_actor"]
                if "actor" in raw:
                    if raw["actor"] not in ("me", "other", "unknown") or action not in ("confirm", "progress", "update"):
                        raise ValueError("责任人参数无效。")
                    new_actor = raw["actor"]
                commitments.validate_transition(action, row["status"], new_actor, p_status)
                if action == "confirm" and new_actor not in ("me", "other"):
                    raise ValueError("确认待办需指定责任人 me 或 other。")
                if "due" in raw:
                    due_val = raw["due"]
                    if due_val in (None, ""):
                        new_due = None
                    elif isinstance(due_val, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", due_val):
                        from datetime import date
                        date.fromisoformat(due_val)
                        new_due = due_val
                    else:
                        raise ValueError("截止日须为 YYYY-MM-DD。")
                if action == "postpone" and (not new_due or new_due <= (row["due"] or "")):
                    raise ValueError("延期日期须晚于原截止日。")
                if "title" in raw:
                    if not isinstance(raw["title"], str) or not 1 <= len(raw["title"].strip()) <= 220:
                        raise ValueError("事项标题须为 1 至 220 字。")
                    new_title = raw["title"].strip()
                if action == "progress" and all(k not in raw for k in ("progress_status", "progress_note", "actor", "due", "title")):
                    raise ValueError("更新进展时请至少提供进展状态、进展备注、责任人、截止日或事项之一。")
                next_p_status = (
                    p_status if p_status is not None else (
                        "done" if action == "complete" else
                        "cancelled" if action == "ignore" else
                        "not_started" if action == "reopen" else
                        prev_prog.get("progress_status", "")
                    )
                )
                next_p_note = p_note if p_note is not None else prev_prog.get("progress_note", "")
                t_entry = dict(item_id=item_id, kind="task", task_id=task_id, revision=revision,
                               action=action, actor=new_actor, due=new_due, title=new_title,
                               progress_status=next_p_status, progress_note=next_p_note,
                               has_progress=("progress_status" in raw or "progress_note" in raw or action in ("progress", "complete", "ignore", "reopen")))
                if hint:
                    t_entry["hint_ref"] = hint["hint_ref"]
                if derived:
                    t_entry["projected_status"]=task["status"]
                    t_entry["projected_evidence"]=task.get("resolution_ref") or task["primary_message"]
                token_items.append(t_entry)
                before = dict(status=task["status"], actor=row["actor"], due=row["due"], title=row["title"],
                              progress_status=prev_prog.get("progress_status", ""),
                              progress_note=prev_prog.get("progress_note", ""))
                after = dict(action=action,
                             status=(commitments.TRANSITIONS[action][1] if action in commitments.TRANSITIONS else row["status"]),
                             actor=new_actor, due=new_due, title=new_title,
                             progress_status=next_p_status, progress_note=next_p_note)
                response_items.append(dict(item_id=item_id, kind="task", field="task",
                                          before=before, after=after, name=task["name"],
                                          evidence_refs=[v for v in (task.get("primary_message"),
                                              hint and hint["evidence_ref"]) if v],
                                          task_id=task_id, revision=revision,
                                          reason=hint["label"] if hint else "task_change"))
                continue

            name, card = _resolve_name(raw, ref_map, name_map)
            if card.get("identity_warning") or (card.get("alias_candidates") and ("candidate_ref" in raw or "suggestion_id" in raw)):
                raise ReviewError("INVALID", "联系人姓名归属存在冲突，请先在对话中核对。")
            if defaults is None:
                defaults = crm._inheritance(conn)
            if name not in profiles:
                profiles[name] = crm._load(conn, name, defaults=defaults)
            old_fields, version, _ = profiles[name]
            if "version" in raw and raw["version"] != version:
                raise ReviewError("STALE", "档案版本已变化，请刷新后重新预览。")

            s_id, decision, s_field, s_value, s_evv, s_refs = None, None, None, None, None, []
            if "candidate_ref" in raw:
                if set(raw) - {"item_id", "person_ref", "name", "version", "candidate_ref"}:
                    raise ValueError("档案候选不能与其他操作混用。")
                candidate = next((c for c in card["profile_candidates"]
                                  if c["candidate_ref"] == raw["candidate_ref"]), None)
                if not candidate:
                    raise ReviewError("STALE", "建档证据已变化，请重新查看。")
                field = candidate["field"]
                before = old_fields.get(field, "")
                after = candidate["value"]
                patch = {field: after}
                crm._patch({}, patch)
                reason = candidate["source"]
                s_evv = "profile:" + candidate["candidate_ref"]
                s_refs = [candidate["evidence_id"]]
            elif "suggestion_id" in raw:
                if set(raw) - {"item_id", "person_ref", "name", "version", "suggestion_id", "decision"}:
                    raise ValueError("建议预览项包含不支持的字段。")
                s = sugg_map.get(raw["suggestion_id"])
                if not s or s["name"] != name or raw.get("decision") not in ("accept", "reject"):
                    raise ValueError("建议不存在或已处理，请重新查询建议。")
                s_id, decision = s["suggestion_id"], raw["decision"]
                s_field, s_value = s["field"], s["proposed_value"]
                s_evv, s_refs = s["evidence_version"], list(s.get("all_evidence_ids") or s["evidence_refs"])
                patch = {}
                if decision == "accept" and s_field == "category":
                    patch = {"category": s_value}
                elif decision == "accept" and s_field == "tag":
                    patch = {"add_tags": [s_value]}
                field = s_field
                before = (card.get("category", "") if s_field == "category"
                          else (card.get("tag_list", []) if s_field == "tag" else s.get("current_value", "")))
                after = ((card.get("tag_list", []) + [s_value]) if s_field == "tag" and decision == "accept"
                         else (s_value if decision == "accept" else before))
                reason = s["reason"]
            else:
                if "undo_event_id" in raw or raw.get("undo_latest") is True:
                    if set(raw) - {"item_id", "person_ref", "name", "version", "undo_event_id", "undo_latest"}:
                        raise ValueError("撤销预览项包含不支持的字段。")
                    patch, ev_id = _latest_undo(conn, name, raw.get("undo_event_id"), current=old_fields)
                    if not patch:
                        raise ReviewError("STALE", "没有可安全撤销的差异。")
                    field = "profile"
                    before = {k: old_fields.get(k, "") for k in patch}
                    after = dict(patch)
                    reason = "undo_preview"
                    s_evv = f"undo:{ev_id}"
                elif "changes" in raw:
                    if set(raw) - {"item_id", "person_ref", "name", "version", "changes"} or not isinstance(raw["changes"], dict):
                        raise ValueError("档案变更字段不正确。")
                    try:
                        computed = crm._patch(old_fields, raw["changes"])
                    except ValueError as exc:
                        raise ValueError(str(exc)) from exc
                    patch = dict(raw["changes"])
                    patch.pop("name", None)
                    patch.pop("version", None)
                    changed_keys = [k for k in (*crm.FIELDS, "tags")
                                    if computed.get(k) != old_fields.get(k)]
                    field = changed_keys[0] if len(changed_keys) == 1 else "profile"
                    before = {k: old_fields.get(k, "") for k in changed_keys}
                    after = {k: computed.get(k, "") for k in changed_keys}
                    reason = "profile_edit"
                    s_evv = f"edit:{hashlib.sha256(json.dumps(patch, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]}"
                    s_refs = []
                else:
                    raise ValueError("预览项缺少 suggestion_id、changes 或 task 操作。")

            for key in set(patch).intersection(crm.FIELDS):
                if (name,key) in profile_keys:
                    raise ValueError("同一批次不能重复修改同一个档案字段。")
                profile_keys.add((name,key))
            entry = dict(item_id=item_id, kind="profile", name=name, version=version, patch=patch,
                         suggestion_id=s_id, decision=decision, field=field, proposed_value=s_value,
                         evidence_version=s_evv, evidence_ids=s_refs)
            token_items.append(entry)
            response_items.append(dict(
                item_id=item_id, kind="profile", field=field,
                before=before if isinstance(before, (str, list)) else before,
                after=after, evidence_refs=[s_id] if s_id else s_refs,
                name=name, person_ref=profile_advisor.person_ref(name), version=version,
                suggestion_id=s_id, decision=decision, reason=reason,
            ))

    preview_ref, expires_at = _encode(db, scope, {"items": token_items})
    return dict(preview_ref=preview_ref, expires_at=expires_at, expires_in=TTL_SECONDS, items=response_items)


def _allowed_capture_ids(db):
    from .contact_directory import _eligible
    with closing(direct.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma query_only=on")
        return {r["cid"] for r in _eligible(conn, Path(db).resolve(), slim=True)}


def _apply_task(conn, entry, live):
    row = conn.execute("select * from commitments where id=?", (entry["task_id"],)).fetchone()
    if not row or row["revision"] != entry["revision"]:
        raise ReviewError("STALE", "待办已被修改，本次未写入。")
    action = entry["action"]
    if action == "update":
        if row["status"] not in ("candidate", "open"):
            raise ReviewError("STALE", "待办状态已变化，本次未写入。")
        new_state = row["status"]
    else:
        allowed_states = commitments.TRANSITIONS[action][0]
        if row["status"] not in allowed_states and not commitments.projected_transition(live,action):
            raise ReviewError("STALE", "待办状态已变化，本次未写入。")
        new_state = commitments.TRANSITIONS[action][1]
    new_actor = entry["actor"] or row["actor"]
    if action == "confirm" and new_actor not in ("me", "other"):
        raise ReviewError("INVALID", "确认待办需指定责任人。")
    if action == "reopen":
        new_actor = "unknown"
    new_due = entry["due"]
    new_title = entry["title"] or row["title"]
    stamp = now_iso()
    conn.execute("""update commitments set status=?,actor=?,due=?,title=?,revision=revision+1,updated_at=?
        where id=?""", (new_state, new_actor, new_due, new_title, stamp, row["id"]))
    conn.execute("""insert into commitment_events(task_id,action,revision,actor,title,due,created_at)
        values(?,?,?,?,?,?,?)""", (row["id"], action, row["revision"] + 1, new_actor, new_title, new_due, stamp))
    if entry.get("has_progress") or entry.get("progress_status") or entry.get("progress_note"):
        commitments.ensure_progress_table(conn)
        conn.execute("""insert into commitment_progress(task_id,progress_status,progress_note,updated_at)
            values(?,?,?,?) on conflict(task_id) do update set
            progress_status=excluded.progress_status,progress_note=excluded.progress_note,
            updated_at=excluded.updated_at""",
            (row["id"], entry.get("progress_status") or "", entry.get("progress_note") or "", stamp))
    if crm22.has_tables(conn):
        conn.execute("""insert into crm22_task_meta(task_id,followup_actor) values(?,?)
            on conflict(task_id) do update set followup_actor=excluded.followup_actor""",
                     (row["id"], new_actor if new_actor in ("me", "other", "unknown") else "unknown"))
    return row["id"], new_state, row["revision"] + 1


def apply(db, args):
    if not isinstance(args, dict) or set(args) - {"preview_ref", "selected", "request_id"}:
        raise ValueError("应用参数不正确。")
    preview_ref, selected, request_id = args.get("preview_ref"), args.get("selected"), args.get("request_id")
    if (not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id)
            or not isinstance(selected, list) or not selected or len(selected) > 30
            or any(not isinstance(s, str) for s in selected) or len(set(selected)) != len(selected)):
        raise ReviewError("INVALID", "request_id 或 selected 参数无效。")

    db = Path(db).resolve()
    scope = _scope(db)
    body = _decode_token(db, scope, preview_ref)
    all_items = {it["item_id"]: it for it in body["items"]}
    if any(s not in all_items for s in selected):
        raise ReviewError("INVALID", "所选变更项不在本次预览中。")

    digest = hashlib.sha256(json.dumps([preview_ref, sorted(selected)], ensure_ascii=False).encode()).hexdigest()
    has_tasks = any(all_items[s]["kind"] == "task" for s in selected)
    needs_evidence = has_tasks or any(
        (all_items[s].get("evidence_version") or "").startswith("profile:") for s in selected)

    with connect(db) as conn:
        conn.execute("begin immediate")
        try:
            if not crm22.has_tables(conn):
                raise ReviewError("UNAVAILABLE", "资料库尚未升级至 v2.2 结构，请先升级副本。")
            receipt = conn.execute("""select payload_digest,result_ref from crm22_receipts
                where session_scope=? and request_id=?""", (scope, request_id)).fetchone()
            if receipt:
                if receipt["payload_digest"] != digest:
                    raise ReviewError("INVALID", "同一请求编号已用于不同内容。")
                out = json.loads(receipt["result_ref"])
                conn.rollback()
                return dict(out, duplicate=True)

            # Re-read evidence under the write lock, including card changes since preview.
            if needs_evidence:
                cards, _, name_to_card = _contacts_and_maps(db)
                defaults = crm._inheritance(conn) if any(all_items[s]["kind"] != "task" for s in selected) else {}
                if has_tasks:
                    allowed_captures = _allowed_capture_ids(db)
                    live_tasks = {t["task_id"]: t for c in cards for t in c["tasks"]}
            else:
                (_, _, name_to_card), defaults = _profile_roster(db)
            # Preflight every selected item before writing anything.
            for sid in selected:
                it = all_items[sid]
                if it["kind"] == "task":
                    live = live_tasks.get(it["task_id"])
                    if not live:
                        raise ReviewError("NOT_VISIBLE", "待办已不可见，未写入。")
                    if it.get("projected_status") and (live["status"]!=it["projected_status"] or
                            (live.get("resolution_ref") or live.get("primary_message"))!=it["projected_evidence"]):
                        raise ReviewError("STALE", "承诺或后续回复已变化，请重新核对。")
                    if it.get("hint_ref") and it["hint_ref"] != (live.get("lifecycle_hint") or {}).get("hint_ref"):
                        raise ReviewError("STALE", "履约线索已变化，请重新核对。")
                    row = conn.execute("select revision,status from commitments where id=?",
                                       (it["task_id"],)).fetchone()
                    has_src = conn.execute("""select 1 from commitment_sources where task_id=?""",
                                          (it["task_id"],)).fetchall()
                    src_ok = any(r[0] in allowed_captures for r in has_src)
                    if not row or row["revision"] != it["revision"] or not src_ok:
                        raise ReviewError("STALE" if row and src_ok else "NOT_VISIBLE",
                                          "待办或证据状态已变化，本次未写入。")
                else:
                    if it["name"] not in name_to_card:
                        raise ReviewError("NOT_VISIBLE", "联系人当前不可见，本次未写入。")
                    if name_to_card[it["name"]].get("identity_warning"):
                        raise ReviewError("INVALID", "联系人姓名归属冲突，本次未写入。")
                    ev = it.get("evidence_version") or ""
                    if ev.startswith("profile:") and not any(
                            "profile:" + c["candidate_ref"] == ev and it["patch"] == {c["field"]: c["value"]}
                            for c in name_to_card[it["name"]]["profile_candidates"]):
                        raise ReviewError("STALE", "建档证据已变化，本次未写入。")
                    _, live_version, _ = crm._load(conn, it["name"], defaults=defaults)
                    if live_version != it["version"]:
                        raise ReviewError("STALE", "档案版本已变化，本次未写入。")

            updated = []
            written = 0
            touched_names = []
            for sid in selected:
                it = all_items[sid]
                if it["kind"] == "task":
                    tid, state, rev = _apply_task(conn, it, live_tasks[it["task_id"]])
                    touched_names.extend(
                        r[0] for r in conn.execute("""select p.name from commitment_sources s
                            join captures c on c.id=s.capture_id join people p on p.id=c.person_id
                            where s.task_id=? limit 1""", (tid,)).fetchall())
                    updated.append(dict(task_id=tid, revision=rev, status=state))
                    written += 1
                    continue

                name = it["name"]
                if it["patch"]:
                    res = crm.apply_profile_patch(conn, name, it["patch"], defaults=defaults)
                    new_version = res["version"]
                    if res["changed"]:
                        written += 1
                else:
                    new_version = crm._load(conn, name, defaults=defaults)[1]
                touched_names.append(name)
                owner_row = conn.execute("select id from people where name=?", (name,)).fetchone()
                owner_id = int(owner_row[0]) if owner_row else None
                if it.get("suggestion_id") and it.get("decision") in ("accept", "reject") and owner_id:
                    state = "accepted" if it["decision"] == "accept" else "rejected"
                    s_id = it["suggestion_id"]
                    conn.execute("""insert into crm22_suggestions
                        (suggestion_id,owner_id,field,proposed_value,evidence_version,state,revision,updated_at)
                        values(?,?,?,?,?,?,1,?)
                        on conflict(owner_id,field,proposed_value,evidence_version) do update set
                        state=excluded.state,revision=crm22_suggestions.revision+1,updated_at=excluded.updated_at""",
                        (s_id, owner_id, it["field"], it["proposed_value"] or "", it["evidence_version"] or "", state, now_iso()))
                    srow = conn.execute("select suggestion_id from crm22_suggestions where owner_id=? and field=? and proposed_value=? and evidence_version=?",
                                        (owner_id, it["field"], it["proposed_value"] or "", it["evidence_version"] or "")).fetchone()
                    real_sid = srow[0] if srow else s_id
                    for mid in (it.get("evidence_ids") or [])[:20]:
                        if conn.execute("select 1 from crm22_messages where message_id=?", (mid,)).fetchone():
                            conn.execute("insert or ignore into crm22_evidence values(?,?)", (real_sid, mid))
                updated.append(dict(person_ref=profile_advisor.person_ref(name), version=new_version))

            result = dict(request_id=request_id, updated=updated, written=written, stale=0)
            non_sensitive_ref = dict(request_id=request_id, updated=updated)
            conn.execute("insert into crm22_receipts(session_scope,request_id,payload_digest,result_ref,recorded_at) values(?,?,?,?,?)",
                         (scope, request_id, digest, json.dumps(non_sensitive_ref, ensure_ascii=False), now_iso()))
            conn.commit()
            return result
        except BaseException:
            conn.rollback()
            raise
