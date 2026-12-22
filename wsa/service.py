"""Shared application boundary for UI, CLI and local agent transports."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from . import collaboration, commitments, local_model, memory_cards, proactive, watch_service
from .library import search_messages

AGENT_OPS = ("local_model_status","prepare_followup","list_handoffs","update_handoff")
SHARED = (*AGENT_OPS,"get_daily_brief","record_brief_feedback","get_memory_card","update_memory_card",
          "list_commitments","update_commitment",*watch_service.TOOLS)


@dataclass(frozen=True)
class RelationshipService:
    db: Path
    agent: str = "local"

    @classmethod
    def host(cls, db):
        return cls(Path(db).resolve(),collaboration.identity(os.environ.get("WSA_AGENT_ID","local")))

    def call(self, operation, args=None):
        if args is None:
            args = {}
        if not isinstance(args,dict) or not isinstance(operation,str):
            raise ValueError("操作与参数无效。")
        if {"db","db_path","agent","agent_id","requester"}.intersection(args):
            raise ValueError("资料库和 Agent 由宿主绑定。")
        fields = set(args)
        if operation in watch_service.TOOLS:
            return watch_service.control(self.db,operation,args)
        if operation in ("get_daily_brief","record_brief_feedback"):
            if (operation=="get_daily_brief") == (not fields):
                return proactive.dispatch(self.db,args)
        elif operation in ("get_memory_card","update_memory_card"):
            if (operation=="get_memory_card") == (fields=={"name"}):
                return memory_cards.dispatch(self.db,args)
        elif operation in ("list_commitments","update_commitment"):
            return commitments.dispatch(self.db,"list" if operation=="list_commitments" else "update",args)
        elif operation=="search_messages" and fields <= {"query","page","month","sort"}:
            return search_messages(self.db,**args)
        elif operation=="local_model_status" and fields=={"provider"}:
            return local_model.status(args["provider"])
        elif operation=="prepare_followup" and "name" in args and fields <= {"name","provider","tone"}:
            return collaboration.propose(self.db,**args)
        elif operation=="list_handoffs" and not args:
            return collaboration.jobs(self.db,self.agent)
        elif operation=="update_handoff" and "action" in args:
            return collaboration.change(self.db,self.agent,**args)
        raise ValueError("操作与参数不匹配。")


def tool_specs():
    provider={"type":"string","enum":list(local_model.PROVIDERS)}
    def spec(name,description,fields,required=(),write=False):
        return {"name":name,"description":description,
                "inputSchema":{"type":"object","properties":fields,"required":list(required),"additionalProperties":False},
                "annotations":{"readOnlyHint":not write,"destructiveHint":False,"idempotentHint":not write}}
    return [
        spec("local_model_status","检查本地模型可用性，不发送联系人资料。",{"provider":provider},["provider"]),
        spec("prepare_followup","根据已核实的待办或下次交流计划生成只读跟进草稿。默认规则；用户要求本地润色时才选择模型。",
             {"name":{"type":"string"},"provider":provider,"tone":{"type":"string","enum":list(collaboration.TONES)}},["name"]),
        spec("list_handoffs","列出当前宿主发起或收到的本地协作和事件。",{}),
        spec("update_handoff","用户明确同意后处理协作。create 需 name、assignee、request_id、context_key；后续需 job_id、revision；submit 还需 draft。accept 仅存入人工草稿箱。",
             {"action":{"type":"string","enum":["create",*collaboration.STEPS]},
              "name":{"type":"string"},"assignee":{"type":"string"},"request_id":{"type":"string"},
              "context_key":{"type":"string"},"job_id":{"type":"integer"},"revision":{"type":"integer"},
              "draft":{"type":"string","maxLength":220},"confirmed":{"type":"boolean","enum":[True]},
              "confirmation_text":{"type":"string","enum":[collaboration.CONFIRM]}},
             ["action","confirmed","confirmation_text"],write=True),
    ]
