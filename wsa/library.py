"""Read-only projection of existing assistant stores and explicit local intake."""
from __future__ import annotations

import base64
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import groupby
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
from threading import Lock
import time
import tomllib
from importlib.metadata import version, PackageNotFoundError

from . import messages
from .messages import display as _display, key as _key

from .layout import split_window, sidebar_titles, history_messages, uncertain_window, PENDING, UNASSIGNED
from .identity import links, tagged
from .privacy import redact_payload
from .observations import OCRObservation
from .ocr import CaptureError, capture_screenshot, frontmost_window_id, ocr_image
from .store import ingest_capture

PAGE_SIZE = 40
IMAGE_LIMIT = 16 * 1024 * 1024

@dataclass(frozen=True)
class Entry:
    number: int
    at: str
    name: str
    body: str
    sidebar: str
    keywords: str
    reviewed: bool
    owner_id: int = 0
    owner: str = ""
    target_id: int = 0
    pending: bool = False
    message_at: str = ""
    messages: tuple = ()
    speaker: str = ""
    slot: int = 0


def _read(path):
    if not path.is_file():
        return (), ()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.execute("pragma query_only = on")
        conn.execute("pragma trusted_schema = off")
        conn.execute("begin")
        tables = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
        if not {"people", "captures", "ocr_observations"} <= tables:
            raise ValueError("需要微信助手的 social.db 或文字采集.sqlite。微信加密备份无法直接读取。")
        notes = {}
        if "contact_enrichments" in tables:
            for name, fields in conn.execute("select person_name, fields_json from contact_enrichments"):
                try:
                    notes[name] = " ".join(map(str, json.loads(fields).values()))
                except (ValueError, AttributeError):
                    continue
        reviews, speakers = {}, {}
        if "ocr_reviews" in tables:
            for capture, seq, status, text, speaker in conn.execute(
                """select o.capture_id,o.sequence,r.status,r.corrected_text,r.corrected_speaker
                   from ocr_observations o join ocr_reviews r on r.observation_id=o.id"""
            ):
                edits = reviews.setdefault(capture, {})
                if speaker and status == "corrected":
                    speakers.setdefault(capture, {})[seq] = speaker
                if status in {"corrected", "rejected"}:
                    edits[seq] = (text or "") if status == "corrected" else ""
        columns = {r[1] for r in conn.execute("pragma table_info(ocr_observations)")}
        roles = ",".join(col if col in columns else "null" for col in ("role", "subrole"))
        aliases = links(conn)
        people = dict(conn.execute("select name,id from people"))
        times = dict(conn.execute("select capture_id,message_at from message_times")) if "message_times" in tables else {}
        entries = []
        labels = {}

        def remember(name, kind, number=0, at=""):
            if name in UNASSIGNED or not name:
                return
            clean = _display(name)
            key = (clean, kind)
            if key not in labels or at > labels[key].at:
                labels[key] = Entry(number, at, clean, kind, "", _key(clean), False)

        for name, alternate, note in conn.execute("select name,aliases_json,notes from people"):
            notes[name] = " ".join((notes.get(name, ""), note or "", alternate or ""))
        for name in notes:
            remember(name, "助手联系人标签")

        # Stream legacy geometry in capture order instead of one query per frame.
        records = conn.execute(
            f"""select capture_id,text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,source,sequence,{roles}
                from ocr_observations where bbox_x is not null order by capture_id,sequence"""
        )
        groups = groupby(records, key=lambda r: r[0])
        group_id, group = next(groups, (None, ()))
        for n, at, name, clean, corrected, source, raw in conn.execute(
            """select c.id,c.captured_at,p.name,c.clean_text,c.corrected_text,c.source,c.raw_text
               from captures c join people p on p.id=c.person_id order by c.id"""
        ):
            # Older captures predate right-hand title detection. Reinterpret
            # geometry in memory only. Never undo manual review decisions.
            owner = name
            pending = source.startswith("pending:")
            messages = ()
            body = corrected if corrected is not None else clean
            sidebar = ""
            checked = n in reviews or corrected is not None
            if not pending and not source.startswith("verified:"):
                while group_id is not None and group_id < n:
                    group_id, group = next(groups, (None, ()))
                rows = tuple(OCRObservation(*r[1:8], sequence=r[8], role=r[9], subrole=r[10])
                             for r in group) if group_id == n else ()
                layout = split_window(rows)
                if checked:
                    # Retain the reviewed transcript. Geometry is only needed for
                    # timestamp/speaker boundaries, never to overwrite corrections.
                    if layout and layout.history and n in reviews and body:
                        messages = tuple(history_messages(layout, reviews[n], speakers.get(n)))
                elif layout:
                    for label in sidebar_titles(layout):
                        remember(label, "左栏标题候选", n, at)
                    if name in UNASSIGNED:
                        name = layout.title
                    body = layout.transcript
                    messages = tuple(history_messages(layout))
                    sidebar = "\n".join(row.text for row in layout.sidebar)
                elif uncertain_window(rows):
                    pending = True
                elif name == "微信会话列表":
                    sidebar, body = body, ""
            if pending:
                name, body = PENDING, raw
            elif body:
                name = aliases.get(owner, name)
                remember(name, "会话标题候选", n, at)
            words = "" if pending else " ".join([name, owner, notes.get(owner, ""), notes.get(name, "")])
            entries.append(Entry(n, at, _display(name), _display(body), _display(sidebar),
                                 _key(_display(words)), checked, people[owner], _display(owner),
                                 people.get(aliases.get(owner), 0), pending, times.get(n, ""), messages))
        contacts = tuple(
            Entry(row.number, row.at, row.name, row.body, "",
                  _key(row.name + " " + _display(notes.get(row.name, ""))), False)
            for row in labels.values()
            if not (row.body == "助手联系人标签" and (row.name, "会话标题候选") in labels)
        )
        return tuple(entries), contacts


def _version(path):
    def stat(f):
        try:
            s = f.stat()
            return s.st_ino, s.st_size, s.st_mtime_ns
        except FileNotFoundError:
            return None
    # SQLite may create an empty WAL on the first read without changing data.
    wal = stat(Path(str(path) + "-wal"))
    return stat(path), wal if wal and wal[1] else None


def _runtime_version():
    config = Path(__file__).resolve().parents[1] / "pyproject.toml"
    if config.is_file():
        with config.open("rb") as f:
            project = tomllib.load(f).get("project", {})
        if project.get("name") == "wechat-social-assistant":
            return f"· 源码版 {project['version']}"
    try:
        return "· 安装版 " + version("wechat-social-assistant")
    except PackageNotFoundError:
        return "· 本地版"


class Library:
    """Only paths selected at launch are addressable. All writes target the primary."""
    def __init__(self, db, history=()):
        self.paths = tuple(dict.fromkeys(Path(p).expanduser().resolve() for p in (db, *history)))
        self.version = _runtime_version()
        self.cache = {}
        self.generations = {}
        self.lock = Lock()
        self.intake = Lock()
        self.session = None

    def _entries(self, path):
        with self.lock:
            version = _version(path)
            if path not in self.cache or self.cache[path][0] != version:
                self.cache[path] = version, _read(path), secrets.token_hex(16)
            return self.cache[path][1:]

    def _indexed(self, path, **filters):
        if not path.is_file():
            return None
        version = _version(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("pragma trusted_schema=off")
            conn.execute("pragma query_only=on")
            conn.execute("begin")
            page = messages.page(conn, **filters)
        if not page:
            return None
        with self.lock:
            if path not in self.generations or self.generations[path][0] != version:
                self.generations[path] = version, secrets.token_hex(16)
            return page, self.generations[path][1]

    def search(self, data):
        query = _key(str(data.get("query", "")))
        month = str(data.get("month", ""))
        source = str(data.get("source", ""))
        zone = data.get("zone", "")
        page = max(0, int(data.get("page", 0)))
        if not isinstance(zone, str) or zone not in {"", "正文", "左栏", "待确认", "名称", "消息"}:
            raise ValueError("未知记录范围。")
        if page > 10000000:
            raise ValueError("页码超出范围。")
        sort_time = zone == "消息" and data.get("sort") == "message"
        matches, sources, months = [], [], set()
        single = len(self.paths) == 1 or bool(source)
        skipped = 0
        extra = 0
        waiting = 0
        seen_messages = set()
        exporting = data.get("export") is True
        snapshot = []
        for i, path in enumerate(self.paths):
            try:
                indexed = None
                if zone not in {"待确认", "名称"}:
                    indexed = self._indexed(path, zone=zone, query=query, month=month,
                                            sort_time=sort_time, limit=PAGE_SIZE if single else (page+1)*PAGE_SIZE,
                                            offset=page*PAGE_SIZE if single else 0)
                if indexed is not None:
                    (hits, total, count, dates, pending, engine), generation = indexed
                    sources.append(dict(path=str(path), count=count, error="", engine=engine))
                    if source and source != str(i):
                        continue
                    if exporting:
                        snapshot.append([i, generation])
                    months.update(dates)
                    waiting += pending
                    if single:
                        skipped = page * PAGE_SIZE
                    extra += total - len(hits)
                    for hit in hits:
                        content = hit["body"]
                        if hit["stamp"]:
                            content = f"{hit['speaker']} · {hit['stamp']}\n{content}"
                        row = Entry(hit["capture"], hit["at"], _display(hit["name"]), "", "", "",
                                    bool(hit["reviewed"]), hit["owner_id"], _display(hit["owner"]),
                                    hit["target_id"], False, hit["message_at"] or "",
                                    speaker=_display(hit["speaker"]), slot=hit["slot"])
                        matches.append((row.at, row.number, i, hit["zone"], row, _display(content)))
                    continue
                (rows, contacts), generation = self._entries(path)
                error = "" if path.is_file() else ("尚未采集" if not i else "找不到历史库")
            except (ValueError, sqlite3.Error, OSError):
                generation = None
                rows, contacts, error = (), (), "无法读取，请检查微信助手数据库格式与权限"
            sources.append(dict(path=str(path), count=len(rows), error=error))
            if source and source != str(i):
                continue
            if exporting:
                if generation is None or (i and error):
                    raise ValueError("存在未读出的资料库，请先检查来源。")
                snapshot.append([i, generation])
            months.update(row.at[:7] for row in rows)
            waiting += sum(row.pending for row in rows)
            if zone == "名称":
                for row in contacts:
                    if not query or query in row.keywords:
                        matches.append((row.at, row.number, i, zone, row, row.body))
                continue
            for row in reversed(rows):
                if month and not row.at.startswith(month):
                    continue
                if row.pending:
                    if zone == "待确认" and (not query or query in _key(row.body)):
                        matches.append((row.at, row.number, i, zone, row, row.body))
                    continue
                if zone == "消息":
                    if row.message_at and row.body and (not query or query in row.keywords or query in _key(row.body)):
                        matches.append((row.at, row.number, i, zone, replace(row, slot=1), row.body))
                    occurrences = {}
                    for slot, (when, speaker, snippet) in enumerate(row.messages, 1):
                        instant = messages.history_time(when)
                        if not instant or row.message_at:
                            continue
                        fingerprint = (i, row.owner_id, row.name, instant, speaker, snippet)
                        occurrences[fingerprint] = occurrences.get(fingerprint, 0) + 1
                        key = (fingerprint, occurrences[fingerprint])
                        if key in seen_messages:
                            continue
                        seen_messages.add(key)
                        content = _display(f"{speaker} · {when}\n{snippet}")
                        if not query or query in _key(content) or query in row.keywords:
                            matches.append((row.at, row.number, i, zone, replace(row, message_at=instant, speaker=_display(speaker), slot=slot), content))
                    continue
                for channel, content in (("正文", row.body), ("左栏", row.sidebar)):
                    if not content or (zone and zone != channel):
                        continue
                    if query and query not in _key(content) and (channel == "左栏" or query not in row.keywords):
                        continue
                    matches.append((row.at, row.number, i, channel, row, content))
        def order(item):
            try:
                instant = datetime.fromisoformat(item[4].message_at).timestamp() if sort_time else 0
            except (ValueError, OSError, OverflowError):
                instant = float("-inf")
            return instant, item[0], item[1], -item[2]

        matches.sort(key=order, reverse=True)
        total = len(matches) + extra
        start = page * PAGE_SIZE - skipped
        result = []
        for at, n, i, channel, row, content in matches[start:start+PAGE_SIZE]:
            result.append(dict(at=at, id=n, source=i, zone=channel, reviewed=row.reviewed,
                               owner_id=row.owner_id, owner=row.owner, target_id=row.target_id,
                               can_link=row.owner not in UNASSIGNED and not row.pending,
                               message_at=row.message_at, speaker=row.speaker, slot=row.slot,
                               name="左栏会话预览" if channel == "左栏" else row.name, body=content))
        if exporting:
            snapshot.append([zone, query, source, month, sort_time])
            if page and data.get("snapshot") != snapshot:
                raise ValueError("资料库已变化，请刷新后重新导出。")
            if zone == "待确认":
                raise ValueError("请先核对待确认记录。")
            result = redact_payload([{k: item[k] for k in ("at","id","source","zone","name","body","message_at","speaker","slot")}
                                     for item in result])
        return dict(items=result, version=self.version, snapshot=snapshot, waiting=waiting, total=total, sources=sources, months=sorted(months, reverse=True),
                    more=(page+1)*PAGE_SIZE < total)

    def evidence(self, data):
        index = int(data.get("source", -1))
        if not 0 <= index < len(self.paths):
            raise ValueError("资料库不存在")
        with closing(sqlite3.connect(self.paths[index].as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("pragma trusted_schema = off")
            row = conn.execute("select raw_text from captures where id=?", (int(data.get("id", -1)),)).fetchone()
        if not row:
            raise ValueError("该记录已不存在，请刷新。")
        return {"original": _display(row[0])}

    def accept(self, data):
        if not self.intake.acquire(blocking=False):
            raise ValueError("正在识别上一张图片，请稍后重试。")
        try:
            return self._accept(data)
        finally:
            self.intake.release()

    def _accept(self, data):
        kind = data.get("kind")
        if kind not in {"image", "text", "once", "history"}:
            raise ValueError("请选择采集方式。")
        name = str(data.get("name") or "").strip()
        label = str(data.get("label") or "").strip()
        pending = False
        if kind in {"image", "text"} and not isinstance(data.get("content"), str):
            raise ValueError("请选择截图或粘贴文字。")
        if len(name) > 80:
            raise ValueError("会话名称过长。")
        if kind == "text":
            raw = str(data.get("content", "")).strip()
            if not name or not raw:
                raise ValueError("请填写会话名称和粘贴的正文。")
        else:
            with tempfile.TemporaryDirectory(prefix="wsa-import-") as folder:
                file = Path(folder) / "frame.png"
                if kind == "image":
                    buf = base64.b64decode(data.get("content", ""), validate=True)
                    if not buf or len(buf) > IMAGE_LIMIT:
                        raise ValueError("每张图片须在 16 MB 以内。")
                    file.write_bytes(buf)
                else:
                    window = frontmost_window_id()
                    continuation = data.get("session")
                    if continuation and (not self.session or self.session[0] != continuation
                                         or window != self.session[1] or time.monotonic() > self.session[3]):
                        raise CaptureError("窗口已变化或补采已结束，请重新开始。")
                    capture_screenshot(file, mode="window", backend="auto", window_id=window)
                raw = ocr_image(file)
                if kind != "image":
                    layout = split_window(raw.observations)
                    pending = not layout and uncertain_window(raw.observations)
                    if (not layout and not pending) or (layout and not layout.body):
                        raise CaptureError("未识别出聊天区域，请打开具体聊天或改用导入截图。")
                    if frontmost_window_id() != window:
                        raise CaptureError("目标窗口已改变，本次未保存。")
                    name = PENDING if pending else layout.title
                    if continuation and not pending and self.session[2] != name:
                        raise CaptureError("会话已切换，已停止补采。")
                    if pending:
                        self.session = None
                    if kind == "history" and not continuation and not pending:
                        self.session = (secrets.token_urlsafe(24), window, name, time.monotonic()+300)
        if kind == "image" and label and not name:
            layout = split_window(raw.observations)
            name = layout.title if layout else ""
        if label and not pending:
            if not name:
                raise ValueError("请填写会话名称后再添加区分备注。")
            name = tagged(name, label)
        saved = ingest_capture(self.paths[0], raw_text=str(raw), contact_hint=name or None,
                               message_at=(data.get("message_at") or None) if kind=="text" else None,
                               distinct=kind=="text" and data.get("distinct") is True,
                               observations=getattr(raw, "observations", None),
                               source="dashboard-" + kind, interaction_at=None)
        return dict(name=_display(saved.contact_name), inserted=saved.inserted, id=saved.capture_id,
                    pending=saved.pending, session=self.session[0] if kind == "history" and not saved.pending else None)


def search_messages(db, query="", *, page=1, month="", sort="message"):
    """Read-only, redacted transport shared by CLI and MCP. Pages start at 1."""
    if type(page) is not int or page < 1 or not isinstance(query, str) or len(query) > 512:
        raise ValueError("页码从 1 开始，关键词最多 512 字。")
    if not isinstance(month, str) or sort not in ("message", "capture"):
        raise ValueError("时间筛选格式错误。")
    if month:
        datetime.strptime(month, "%Y-%m")
    library = Library(db)
    data = library.search(dict(zone="消息", query=query, month=month, sort=sort, page=page-1))
    source = data["sources"][0]
    if source["error"] and source["error"] != "尚未采集":
        raise ValueError(source["error"])
    items = [{k: item[k] for k in ("id", "slot", "name", "owner", "speaker", "message_at", "at", "body")}
             for item in data["items"]]
    return dict(items=redact_payload(items), page=page, total=data["total"], more=data["more"],
                engine=source.get("engine", "legacy"))
