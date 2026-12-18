import asyncio
import json
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ConfigDict

from app.db import cfg, one, query, revision, version, who
from app.agent import agent_events, tool

router = APIRouter()
busy = set()
slots = asyncio.Semaphore(cfg["parallel"])


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=1200)


def start(uid, sid, text, key=None):
    rid = uuid4().hex
    query(
        "insert into runs(rid,uid,sid,question,status,idem) values(%s,%s,%s,%s,'running',%s)",
        rid,
        uid,
        sid,
        text,
        key,
    )
    return dict(
        rid=rid,
        version=version,
        revision=revision,
        tools=[],
        ttft=None,
        context={},
        index=cfg["index"],
        llm_calls=[],
        cost_reason="local CPU",
        begin=time.monotonic(),
    )


def finish(t, status, answer=None):
    t.update(status=status, seconds=round(time.monotonic() - t.pop("begin"), 5))
    query(
        "update runs set answer=%s,status=%s,trace=%s where rid=%s",
        answer if status == "done" else None,
        status,
        json.dumps(t),
        t["rid"],
    )


@router.get("/trace/{rid}")
def trace(rid: str, user=Depends(who)):
    row = one("select * from runs where rid=%s and uid=%s", rid, user["user_id"])
    if not row:
        raise HTTPException(404)
    return row


@router.get("/traces")
def traces(user=Depends(who)):
    return query(
        "select rid,started,status from runs where uid=%s order by started desc limit 50", user["user_id"]
    )


@router.post("/confirm/{pid}")
async def confirm(pid: str, user=Depends(who)):
    uid = user["user_id"]
    p = one("select * from proposals where uid=%s and pid=%s and active", uid, pid)
    if not p:
        raise HTTPException(409, "Предложение недоступно")
    t = start(uid, p["sid"], "confirm " + pid)
    try:
        ticket = await tool(t, uid, "create_ticket", pid, p["payload"])
        query("update proposals set ticket=%s where pid=%s", ticket["ticket_id"], pid)
    except BaseException:
        finish(t, "error")
        raise
    finish(t, "done", ticket["ticket_id"])
    return dict(ticket_id=ticket["ticket_id"], rid=t["rid"])


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data,ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def chat(
    m: Message, user=Depends(who), idempotency_key: str | None = Header(None, min_length=1, max_length=128)
):
    uid = user["user_id"]
    key = (uid, m.session)
    if key in busy:
        raise HTTPException(409, "Диалог занят")
    if idempotency_key:
        old = one("select * from runs where uid=%s and idem=%s", uid, idempotency_key)
        if old:
            if (old["sid"], old["question"], old["status"]) != (m.session, m.text, "done"):
                raise HTTPException(409, "Ключ уже использован")
            events = [sse("start", old["rid"])]
            if "proposal" in old["trace"]:
                events.append(sse("proposal", old["trace"]["proposal"]))
            events.extend([sse("text", old["answer"]), sse("done", old["rid"])])
            return StreamingResponse(iter(events), media_type="text/event-stream")
    t = start(uid, m.session, m.text, idempotency_key)
    busy.add(key)

    async def stream():
        answer = ""
        status = "cancelled"
        try:
            yield sse("start", t["rid"])
            async with asyncio.timeout(cfg["deadline"]), slots:
                async for event, data in agent_events(m, user, t):
                    if event == "text":
                        if data.strip() and t["ttft"] is None:
                            t["ttft"] = round(time.monotonic() - t["begin"], 5)
                        answer += data
                    yield sse(event, data)
                if not answer.strip():
                    raise ValueError("Пустой ответ")
                status = "done"
        except Exception as e:
            status = "error"
            t["error"] = getattr(e, "detail", type(e).__name__)
        finally:
            busy.discard(key)
            finish(t, status, answer)
        yield sse(status, t.get("error", t["rid"]))

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
