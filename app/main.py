import os
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends
from pydantic import BaseModel, Field

from app.db import cfg, init, one, query, revision, token, version, who
from app.ingest import embed, recall
from app.db import connect
from app.routers import chat


@asynccontextmanager
async def lifespan(app):
    init()
    yield


app = FastAPI(title="NimbusDesk", lifespan=lifespan)
app.include_router(chat.router)


@app.get("/health")
async def health():
    n = one("select count(*) n from docs")["n"]
    async with httpx.AsyncClient(trust_env=False, timeout=cfg["timeout"]) as api:
        r = await api.get(os.environ["DOMAIN"] + "/account", headers={"Authorization": token("alice")})
        r.raise_for_status()
        try:
            ok = (await api.get(os.environ["LLM_URL"] + "/models")).is_success
        except httpx.HTTPError:
            ok = False
    return dict(config=version, revision=revision, chunks=n, domain=True, llm=ok)


class Fact(BaseModel):
    value: str = Field(min_length=1, max_length=256)


@app.put("/memory/{key}")
def save(key: str, f: Fact, user=Depends(who)):
    return one(
        """insert into memory values(%s,%s,%s,1,false,%s)
        on conflict(uid,name) do update set val=excluded.val,v=memory.v+1,
        deleted=false,emb=excluded.emb returning name,v""",
        user["user_id"],
        key,
        f.value,
        embed(key + " " + f.value),
    )


@app.delete("/memory/{key}")
def delete(key: str, user=Depends(who)):
    query("update memory set deleted=true,val='',v=v+1 where uid=%s and name=%s", user["user_id"], key)
    return {"deleted": True}


@app.get("/memory")
def memory(q: str, user=Depends(who)):
    with connect() as db:
        return recall(db, user["user_id"], embed(q))
