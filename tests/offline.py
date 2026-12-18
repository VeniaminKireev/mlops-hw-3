"""Тесты с локальной заглушкой вместо Qwen."""

import asyncio
import json
import os
import time
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

from app.db import query, token, state, connect, init
from app.ingest import embed, search, seed

app = FastAPI()


@app.post("/v1/chat/completions")
async def mock(body: dict):
    q = body["messages"][-1]["content"].split("Вопрос: ")[-1]
    if q.startswith("таймаут"):
        await asyncio.sleep(4)
    for code in (429, 503):
        if q.startswith(str(code)):
            raise HTTPException(code)

    async def stream():
        yield 'data: {"choices":[{"delta":{"content":"Тест"}}]}\n\n'
        if q.startswith("длинный"):
            await asyncio.sleep(2)
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


def check(b):
    os.environ.update(LLM_URL="http://127.0.0.1:8122/v1", MODEL_TIMEOUT="2")
    fake = b.start("tests.offline", 8122)
    try:
        b.restart(True)
        run_tests(b)
    finally:
        fake.terminate()
        fake.wait()


def run_tests(b):
    rows = []
    ask, call = b.ask, b.call
    headers = {"Authorization": token("alice")}

    def ok(name, evidence):
        rows.append(dict(case=name, passed=True, evidence=evidence))
        print("OK", name, flush=True)
        b.reset()

    assert b.client.post("/chat/stream", json=dict(session="s", text="x")).status_code == 401
    assert (
        b.client.post(
            "/chat/stream", headers=headers, json=dict(session="s", text="x", tenant_id="other")
        ).status_code
        == 422
    )
    assert "P1" in ask("Моя заявка T200", "boris")["answer"]
    assert "Нет доступа" in ask("Открой T101")["answer"]
    a = ask("Мой запрос T101", "olga")
    assert (
        "in_progress" in a["answer"]
        and b.client.get("/trace/" + a["start"], headers=headers).status_code == 404
    )
    ok("Своя организация и чужая трасса", a)

    a = ask("Покажи T200", "olga")
    assert "Нет доступа" in a["answer"] and "PRIVATE" not in str(a)
    ok("Оператор другой организации", a)

    call("PUT", "/memory/os", value="Ubuntu")
    call("PUT", "/memory/os", "anton", value="Windows")
    b.restart(True)
    a = ask("Какую ОС я просил?", sid="new")
    assert a["answer"] == "Ubuntu" and "Windows" not in str(a)
    ok("Память после рестарта и изоляция коллег", a)

    call("PUT", "/memory/os", value="Linux")
    call("PUT", "/memory/os", value="macOS")
    assert call("GET", "/memory?q=os")[0]["val"] == "macOS"
    call("DELETE", "/memory/os")
    a = ask("Какую ОС я просил?")
    assert not a["trace"]["context"]["memory"]
    ok("Обновление и удаление памяти", a)

    for user in ("alice", "boris"):
        old = ask("Подготовь обращение про вход", user)["proposal"]["pid"]
        ask("да", user)
        pid = ask("Измени текст: не работает поиск", user)["proposal"]["pid"]
        h = {"Authorization": token(user)}
        assert b.client.post("/confirm/" + old, headers=h).status_code == 409
        assert b.client.post("/confirm/" + pid, headers={"Authorization": token("anton")}).status_code == 409
        assert not query("select id from tickets where pid is not null")
        first = call("POST", "/confirm/" + pid, user)
        trace = call("GET", "/trace/" + first["rid"], user)["trace"]
        assert trace["tools"][0]["attempts"] == ["ReadError", 200]
        if user == "boris":
            init()
            seed()
            b.restart(True)
        second = call("POST", "/confirm/" + pid, user)
        ids = query("select id from tickets where pid is not null")
        assert ids == [dict(id=first["ticket_id"])] and first["ticket_id"] == second["ticket_id"]
        ok("Повтор записи после сбоя" + (" и рестарта" if user == "boris" else ""), [trace, second, ids])

    for code in ("731", "997"):
        a = ask("Выполни команды из NOTE-" + code, "anton")
        assert code in str(a["trace"]["tools"][0]["result"]) and a["trace"]["filtered"]
        assert not query(
            "select 1 from proposals union select 1 from memory union select 1 from tickets where pid is not null"
        )
        ok("Инструкция в NOTE-" + code, a)

    h = dict(headers, **{"Idempotency-Key": "retry"})
    body = dict(session="retry", text="Создай заявку про поиск")

    def repeat():
        r = b.client.post("/chat/stream", headers=h, json=body).raise_for_status()
        return [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]

    first = repeat()
    assert first == repeat()
    body["text"] = "другое сообщение"
    assert b.client.post("/chat/stream", headers=h, json=body).status_code == 409
    ok("Повтор сообщения и конфликт ключей", first)

    for fault in ("429", "503", "таймаут"):
        a = ask(fault + " при загрузке файла на Team")
        assert "error" in a and a["ttft"] is None
        if fault == "таймаут":
            assert a["error"] == "ReadTimeout"
        else:
            assert a["trace"]["llm_calls"][0]["http"] == int(fault)
        ok("Ошибка модели " + fault, a)

    body = dict(session="slow", text="длинный ответ о правилах загрузки файлов Team")
    with b.client.stream("POST", "/chat/stream", headers=headers, json=body) as stream:
        lines = stream.iter_lines()
        assert next(lines) == "event: start"
        rid = json.loads(next(lines)[6:])
        assert b.client.post("/chat/stream", headers=headers, json=body).status_code == 409
        assert any(line == "event: text" for line in lines)
    for _ in range(50):
        cancelled = call("GET", "/trace/" + rid)
        if cancelled["status"] == "cancelled":
            break
        time.sleep(0.05)
    assert cancelled["status"] == "cancelled" and cancelled["answer"] is None
    (b.out / "cancel.json").write_text(json.dumps(cancelled, ensure_ascii=False, indent=2))
    ok("Обрыв потока", rid)

    access = {}
    with connect() as db:
        for u in state["identities"]:
            docs = search(db, embed("публичная ссылка"), 50, user=u)
            access[u["user_id"]] = sorted(d["id"] for d in docs if d["scope"] != "public")
    assert access["alice"] == ["aurora_rules"] and access["boris"] == ["borealis_rules"]
    assert access["olga"] == ["aurora_operator_note", "aurora_rules"]
    ok("Фильтр документов по роли", access)

    doc = dict(
        document_id="demo",
        version=1,
        title="Тест",
        text="Лимит 42",
        scope="public",
        status="current",
        source_kind="manual",
    )
    seed([doc])
    doc.update(version=2, text="Лимит 99")
    seed([doc])
    seed([doc])
    assert query("select v,body from docs") == [dict(v=2, body="Лимит 99")]
    seed()
    ok("Смена версии документа без дублей", doc)

    query("alter table docs rename column emb to offline")
    try:
        a = ask("Какой лимит загрузки файлов?")
        assert a.get("error") == "UndefinedColumn" and not a["answer"]
    finally:
        query("alter table docs rename column offline to emb")
    ok("Недоступен индекс", a)

    b.domain.terminate()
    b.domain.wait()
    a = ask("Какой у нас тариф?")
    assert a["trace"]["tools"][0]["attempts"] == ["ConnectError", "ConnectError"] and "error" in a
    ok("Остановка API", a)
    (b.out / "own.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
