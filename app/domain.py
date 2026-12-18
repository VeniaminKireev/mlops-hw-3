from typing import Literal
from uuid import uuid4
from fastapi import FastAPI, Response, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from app.db import connect, state, who

app = FastAPI()
Service = Literal["auth", "upload", "search"]


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service_id: Service
    subject: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1500)
    priority: Literal["P2", "P3"]


class Ticket(Draft):
    priority: Literal["P1", "P2", "P3"]
    ticket_id: str
    user_id: str
    tenant_id: str
    status: str


class Account(BaseModel):
    name: str
    tenant_id: str
    region: str
    plan: str
    storage_used_gib: int
    storage_limit_gib: int


class Status(BaseModel):
    service_id: Service
    region: str
    status: str
    incident_id: str | None
    description: str


@app.get("/account")
def account(u=Depends(who)) -> Account:
    return Account(**next(a for a in state["accounts"] if a["tenant_id"] == u["tenant_id"]))


@app.get("/status/{service}")
def status(service: Service, u=Depends(who)) -> Status:
    for s in state["service_statuses"]:
        if s["region"] == account(u).region and s["service_id"] == service:
            return Status(**s)
    raise HTTPException(404)


@app.get("/ticket/{tid}")
def get_ticket(tid: str, u=Depends(who)) -> Ticket:
    with connect() as c:
        row = c.execute(
            """select payload from tickets where id=%s and payload->>'tenant_id'=%s and (uid=%s or %s)""",
            (tid, u["tenant_id"], u["user_id"], u["role"] == "operator"),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Нет доступа или обращения")
        return Ticket(**row["payload"])


@app.post("/ticket/{pid}")
def create(pid: str, draft: Draft, response: Response, u=Depends(who)) -> Ticket:
    uid = u["user_id"]
    with connect() as c:
        p = c.execute(
            "select * from proposals where uid=%s and pid=%s and active for update",
            (uid, pid),
        ).fetchone()
        if not p or p["payload"] != draft.model_dump():
            raise HTTPException(409)
        t = Ticket(
            **p["payload"],
            ticket_id="T" + uuid4().hex[:12],
            user_id=uid,
            tenant_id=u["tenant_id"],
            status="open"
        )
        row = c.execute(
            """insert into tickets values(%s,%s,%s,%s)
          on conflict(pid) do update set pid=excluded.pid returning payload""",
            (t.ticket_id, uid, pid, t.model_dump_json()),
        ).fetchone()
    response.headers["x-inserted"] = str(int(row["payload"]["ticket_id"] == t.ticket_id))
    return Ticket(**row["payload"])
