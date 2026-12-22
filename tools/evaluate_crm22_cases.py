#!/usr/bin/env python3
"""Evaluate v2.2 semantic fixtures against real WSA functions.

Gold labels ("expected") are removed from each case before evaluation and are
never read by the evaluator. Only inputs, direction and reference time are used.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wsa import direct, layout, profile_advisor, structuring, task_extract, timeline, watch_service
from wsa.observations import OCRObservation


def _profile_label(case, ref):
    text = case["input"]
    at = datetime.fromisoformat(ref)
    events = [dict(summary=text, kind="text", extractable=True, direction=case.get("direction", "incoming"),
                   evidence_id="m_eval_0", captured_at=ref, time_anchor=None)]
    card = {"name": "合成对象", "timeline": events, "category": "", "tag_list": []}
    confirmed = re.search(r"已确认类别为([^，,。\s]+)", text)
    if confirmed:
        fields = {"category": confirmed.group(1)}
        out = profile_advisor.suggest_contact(card, fields, [])
        return f"preserve:{fields['category']}" if not any(s["field"] == "category" for s in out) else "category_overridden"
    if "已拒绝相同证据" in text:
        # Scenario-state input describes prior user decision; use a concrete
        # synthetic topic message as the underlying evidence to verify suppression.
        seed_text = "电子发票已开好。"
        card["timeline"] = [dict(events[0], summary=seed_text)]
        first = profile_advisor.suggest_contact(card, {}, [])
        if not first:
            return "no_candidate_to_test"
        s = first[0]
        rej = {(s["field"], s["proposed_value"], s["evidence_version"])}
        again = profile_advisor.suggest_contact(card, {}, [], rejected=rej)
        return "suppress" if not any(x["field"] == s["field"] and x["proposed_value"] == s["proposed_value"] for x in again) else "reshown"
    out = profile_advisor.suggest_contact(card, {}, [])
    cat = next((s["proposed_value"] for s in out if s["field"] == "category"), None)
    topic = next((s["proposed_value"] for s in out if s["field"] == "topic"), None)
    if "另一家" in text or "第三方" in text:
        has_partner = any(s["proposed_value"] in ("合作伙伴", "合作关系", "合作") for s in out)
        return "wrong_partner" if has_partner else "no_partner"
    if "扣费项目" in text:
        has_proj = any(s["field"] == "tag" and s["proposed_value"] == "项目" for s in out)
        return "wrong_project_tag" if has_proj else "no_project_tag"
    if cat:
        return "suggest:" + cat
    if topic:
        return "topic:" + topic
    return "none"


def _timeline_label(case, ref):
    text = case["input"]
    at = datetime.fromisoformat(ref)
    if "第一帧" in text and "→" in text:
        m1 = re.search(r"第一帧\s*([^\s→]+)", text)
        m2 = re.search(r"第二帧\s*([^\s→]+)", text)
        a, b = list(m1.group(1)), list(m2.group(1))
        return "sequence:" + "".join(structuring.merge_sequences(a, b))
    if "→" in text:
        left, right = [t.strip() for t in text.split("→", 1)]
        la, lb = left.split(None, 1)
        ra, rb = right.split(None, 1)
        t1, t2 = at - timedelta(days=1), at + timedelta(days=1)
        b1 = timeline.Bubble(lb, case["direction"] if case["direction"] in ("incoming", "outgoing") else "incoming", "", timeline.separator(la, t1), (0,), la)
        b2 = timeline.Bubble(rb, case["direction"] if case["direction"] in ("incoming", "outgoing") else "incoming", "", timeline.separator(ra, t2), (0,), ra)
        stream = timeline.Stream()
        stream.add(1, t1, [b1])
        overlap = stream.add(1, t2, [b2])
        kept = 1 + (0 if 0 in overlap else 1)
        return f"keep:{kept}"
    if "仅见" in text or ("回看" in text and re.search(r"\d{1,2}:\d{2}", text)):
        clock = re.search(r"\d{1,2}:\d{2}", text).group(0)
        info = structuring.anchor_details(clock, at, historical_view="回看" in text)
        return "date_unknown" if info["message_at"] is None and info["time_quality"] == "clock_only" else "date_inferred"
    if re.fullmatch(r"(?:今天|昨天|前天).*\d{1,2}:\d{2}", text.strip()):
        info = structuring.anchor_details(text, at)
        return "anchor:" + info["time_anchor"] if info["time_anchor"] else "date_unknown"
    info = structuring.classify(text)
    if info["kind"] == "voice" and not info["body"]:
        return "voice:no_body"
    if info["kind"] == "image" and not info["extractable"]:
        t = task_extract.analyze_turn(info["body"], case.get("direction", "incoming"), ref)
        return "image:no_task" if task_extract.case_label(t) == "none" else "image_task_leak"
    if info["kind"] == "file":
        return "file:no_task"
    if info["kind"] == "sticker" and not info["body"]:
        return "sticker:no_body"
    if info["kind"] == "quote":
        t = task_extract.analyze_turn(info["body"], case.get("direction", "incoming"), ref)
        return "reply_only:no_new_task" if task_extract.case_label(t) == "none" else "quote_task_leak"
    return "other"


def _window_label(case, ref):
    text = case["input"]
    if "微信后台" in text:
        d = watch_service.frame_decision(app_name="Finder", keep_images=True, header_kind="private")
        return d["label"]
    if "左栏有群名" in text:
        rows = [
            OCRObservation("搜索", 0.99, 0.05, 0.96, 0.04, 0.02),
            OCRObservation("展馆组（12）", 0.99, 0.05, 0.70, 0.1, 0.02),
            OCRObservation("张三", 0.98, 0.25, 0.96, 0.1, 0.02),
        ]
        from dataclasses import replace
        rows[-1] = replace(rows[-1], source="vision-direct-validated")
        title = direct.header(rows)
        verified_private = bool(title and direct.acceptable(title.text))
        d = watch_service.frame_decision(app_name="WeChat", keep_images=True,
                                         header_kind="private" if verified_private else "ambiguous", sidebar_group=True)
        return d["label"]
    if "登录二维码" in text:
        kind = layout.interface_kind("进入微信\n切换账号")
        d = watch_service.frame_decision(app_name="WeChat", keep_images=True,
                                         header_kind="login" if kind == "login" else "ambiguous")
        return d["label"]
    if "标题模糊" in text:
        rows = [OCRObservation("张三", 0.2, 0.25, 0.96, 0.1, 0.02), OCRObservation("搜索", 0.99, 0.05, 0.96, 0.04, 0.02)]
        title = direct.header(rows)
        d = watch_service.frame_decision(app_name="WeChat", keep_images=True,
                                         header_kind="private" if title else "ambiguous")
        return d["label"]
    m = re.search(r"右侧为(.+)$", text)
    title = m.group(1).strip() if m else ""
    d = watch_service.frame_decision(app_name="WeChat", keep_images=True,
                                     header_kind="group" if not direct.acceptable(title) else "ambiguous")
    return d["label"]


def evaluate_case(case, reference):
    kind = case["kind"]
    if kind == "task":
        return task_extract.case_label(task_extract.analyze_sequence(case["input"], case.get("direction", "unknown"), reference))
    if kind == "profile":
        return _profile_label(case, reference)
    if kind == "timeline":
        return _timeline_label(case, reference)
    if kind == "window":
        return _window_label(case, reference)
    raise ValueError(f"unknown kind: {kind}")


def run_fixture(fixture_path: Path) -> dict[str, str]:
    raw = json.loads(fixture_path.read_text(encoding="utf-8"))
    reference = raw["reference"]
    results = {}
    for original in raw["cases"]:
        case = {k: v for k, v in original.items() if k != "expected"}
        results[case["id"]] = evaluate_case(case, reference)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, default=ROOT / "tests/fixtures/crm22_cases.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    predictions = run_fixture(args.fixture)
    rendered = json.dumps(predictions, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
