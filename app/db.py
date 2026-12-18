import os, json, hashlib
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from fastapi import Header, HTTPException

cfg = json.load(open("config.json"))
state = json.load(open("data/service_state.json"))
version = os.getenv("CONFIG", "baseline")
files = sorted(Path("app").rglob("*.py")) + [Path("config.json"), *sorted(Path("data").glob("*.json*"))]
revision = hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()[:12]


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=3)


def token(uid):
    return "Bearer " + os.environ[uid.upper() + "_TOKEN"]


def who(authorization: str = Header("")):
    for u in state["identities"]:
        if authorization == token(u["user_id"]) and len(authorization) > 7:
            return u
    raise HTTPException(401, "Неверный токен")


def init():
    with connect() as c:
        c.execute("""
        create extension if not exists vector with schema public;
        create table if not exists docs(
          id text, v int, chunk int, title text, body text, kind text, emb vector(384),
          primary key(id,v,chunk));
        alter table docs add column if not exists scope text default 'public';
        alter table docs add column if not exists tenant text;
        create table if not exists memory(
          uid text, name text, val text, v int, deleted boolean, emb vector(384),
          primary key(uid,name));
        create table if not exists runs(
          rid text primary key, uid text, sid text, question text, answer text,
          status text, trace jsonb, started timestamptz default now());
        alter table runs add column if not exists idem text;
        create unique index if not exists once_per_user on runs(uid,idem);
        create table if not exists proposals(
          pid text primary key, uid text, sid text, payload jsonb, active boolean, ticket text);
        create table if not exists tickets(
          id text primary key, uid text, pid text unique, payload jsonb);
        """)
        for t in state["tickets"]:
            c.execute(
                "insert into tickets values(%s,%s,null,%s) on conflict do nothing",
                (t["ticket_id"], t["user_id"], json.dumps(t)),
            )


def query(sql, *args):
    with connect() as db:
        cur = db.execute(sql, args)
        if cur.description:
            return cur.fetchall()


def one(sql, *args):
    rows = query(sql, *args)
    return rows[0] if rows else None
