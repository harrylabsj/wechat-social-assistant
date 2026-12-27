"""Visible identity evidence. A matching label never authorizes an identity write."""
from collections import defaultdict
import json
import unicodedata


def key(value):
    return unicodedata.normalize("NFKC", value).strip().casefold() if isinstance(value, str) else ""


def history_names(conn, cards):
    """Recover only names observed under the same stable account, not the full card history."""
    if not cards or not {"before_json", "after_json", "card_id", "id", "action"} <= {
        row[1] for row in conn.execute("pragma table_info(contact_friend_card_events)")
    }:
        return {}
    accounts = {c["card_id"]: key(c.get("wechat_id")) for c in cards}
    result = defaultdict(set)
    # Events contain only changed fields. Walk backwards from today's
    # verified account and stop at the first account change or corrupt delta.
    stopped = set()
    for cid, before, after in conn.execute(
            "select card_id,before_json,after_json from contact_friend_card_events "
            "where action='update' order by id desc"):
        account = accounts.get(cid)
        if not account or cid in stopped:
            continue
        try:
            prior, new = json.loads(before), json.loads(after)
        except (TypeError, ValueError):
            stopped.add(cid)
            continue
        if not all(isinstance(r, dict) and key(r.get("wechat_id", account)) == account for r in (prior,new)):
            stopped.add(cid)
            continue
        for field in ("nickname", "remark"):
            if key(prior.get(field)) != key(new.get(field)) and key(prior.get(field)):
                result[cid].add(key(prior[field]))
    return result


def review(meta, cards, history):
    """Return pairwise review suggestions and separate, non-actionable collision warnings."""
    by_name, by_account, card_names, card_accounts = (defaultdict(set) for _ in range(4))
    accounts = {}
    warnings, pairs = defaultdict(set), {}
    for row in meta:
        name = row["name"]
        accounts[name] = key(row.get("wechat_id"))
        if accounts[name]:
            by_account[accounts[name]].add(name)
        for label in {name, *row.get("source_chats", ())}:
            normalized = key(label)
            if normalized:
                by_name[normalized].add(name)
        if row.get("id_conflict"):
            warnings[name].add("同一档案有多个微信号")
    for names in by_name.values():
        if len(names) > 1:
            for name in names:
                warnings[name].add("多个联系人显示名相同")
    for names in by_account.values():
        if len(names) == 2:
            pairs[tuple(sorted(names))] = "微信号相同，需确认是否合并"
        if len(names) > 2:
            for name in names:
                warnings[name].add("同一微信号对应多个联系人")
    labels = {}
    for index, card in enumerate(cards):
        cid = card.get("card_id") or index
        account = key(card.get("wechat_id"))
        if account:
            card_accounts[account].add(cid)
        current = {key(card.get(k)) for k in ("nickname","remark","display_name")} - {""}
        prior = history.get(cid, set()) - current
        labels[cid] = (account, current, prior)
        for label in current | prior:
            card_names[label].add(cid)
    for cid,(account,current,prior) in labels.items():
        candidates = set(by_account.get(account, ()))
        for label in current | prior:
            names = by_name.get(label, set())
            if len(card_names[label]) > 1:
                for name in names:
                    warnings[name].add("多张资料卡使用同一昵称或备注")
                continue
            if len(names) != 1:
                continue
            name = next(iter(names))
            if accounts[name] and account and accounts[name] != account:
                warnings[name].add("同名资料卡微信号不一致")
            else:
                candidates.add(name)
        if not account:
            continue
        if len(candidates) > 2 or len(card_accounts[account]) > 1:
            for name in candidates:
                warnings[name].add("资料卡对应多个身份，需逐项核实")
        elif len(candidates) == 2:
            reason = ("同一微信号的资料卡有曾用昵称或备注" if any(by_name.get(k) for k in prior)
                      else "同一资料卡的昵称和备注，需确认是否同一人")
            pairs.setdefault(tuple(sorted(candidates)), reason)
    neighbours = defaultdict(set)
    for a,b in pairs:
        neighbours[a].add(b)
        neighbours[b].add(a)
    for name,others in neighbours.items():
        if len(others) > 1:
            warnings[name].add("存在多位可能的关联人")
    suggestions = defaultdict(list)
    for (a,b),reason in sorted(pairs.items()):
        if a in warnings or b in warnings:
            continue
        for name,other in ((a,b),(b,a)):
            suggestions[name].append(dict(name=other, reason=reason))
    return suggestions, {n:"，".join(sorted(v)) + "，请核对" for n,v in warnings.items()}


def audit(db,args):
    from .contact_directory import read_directory
    data = read_directory(db)["crm"]
    cards = data["contacts"]
    state = args.get("state","summary")
    if state not in ("summary","review","conflict","linked","independent"):
        raise ValueError("请选择汇总、待核对、冲突或已关联。")
    if state == "summary" and "name" in args:
        raise ValueError("匿名汇总不接受姓名筛选。")
    names = {c["name"] for c in cards}
    records = dict(review=[], conflict=[], linked=[], independent=[])
    for c in sorted(cards,key=lambda c:c["name"]):
        name = c["name"]
        if c["identity_warning"]:
            records["conflict"].append(dict(name=name,reason=c["identity_warning"]))
        else:
            for item in c["alias_candidates"]:
                if item["name"] in names and name < item["name"]:
                    records["review"].append(dict(name=name,other=item["name"],reason=item["reason"]))
        for member in sorted(set(c["source_chats"])-{name}):
            records["linked"].append(dict(name=name,other=member))
    assigned = {c["friend_card"]["card_id"] for c in cards if c.get("friend_card")}
    for card in data["friend_cards"]:
        if card["card_id"] not in assigned:
            records["independent"].append(dict(card_id=card["card_id"],name=card["display_name"],
                                                has_account=bool(card.get("wechat_id"))))
    counts={k:len(v) for k,v in records.items()}
    counts.update(contacts=len(cards),cards=len(data["friend_cards"]),
                  attached=sum(bool(c.get("friend_card")) for c in cards))
    counts["independent"] = counts["cards"] - counts["attached"]
    if state == "summary":
        return dict(view="identity",counts=counts)
    rows = [r for r in records[state] if not args.get("name") or args["name"] in (r["name"],r.get("other"))]
    page = args.get("page",1)
    return dict(view="identity",state=state,counts=counts,total=len(rows),page=page,
                more=len(rows)>page*20,items=rows[(page-1)*20:page*20])
