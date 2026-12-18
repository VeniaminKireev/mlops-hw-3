import json
from app.db import query
import os
import re
import time
from uuid import uuid4

import httpx
from fastapi import HTTPException
from langgraph.graph import START, END, StateGraph

from app.db import cfg, connect, token, version
from app.domain import Account, Draft, Status, Ticket
from app.ingest import embed, recall, search


async def tool(trace, uid, name, arg="", body=None):
    if len(trace["tools"]) >= cfg["steps"] or any(t["name"] == name for t in trace["tools"]):
        raise HTTPException(409, "Лимит вызовов")
    if name == "get_account" and not arg:
        path, schema = "/account", Account
    elif name == "get_service_status" and arg in ("upload", "search", "auth"):
        path, schema = "/status/" + arg, Status
    elif name == "get_ticket" and re.fullmatch("T[0-9a-f]+", arg):
        path, schema = "/ticket/" + arg, Ticket
    elif name == "create_ticket" and re.fullmatch("[0-9a-f]{32}", arg):
        path, schema = "/ticket/" + arg, Ticket
        body = Draft.model_validate(body).model_dump()
    else:
        raise HTTPException(422, "Неизвестный инструмент или аргумент")

    start = time.monotonic()
    log = dict(name=name, arg=arg, attempts=[])
    trace["tools"].append(log)
    async with httpx.AsyncClient(
        base_url=os.environ["DOMAIN"],
        timeout=cfg["timeout"],
        headers={"Authorization": token(uid)},
        trust_env=False,
    ) as api:
        for i in range(2):
            try:
                r = await api.post(path, json=body) if body else await api.get(path)
                if r.status_code == 404:
                    log["result"] = {"error": "Нет доступа или обращения"}
                else:
                    r.raise_for_status()
                    if os.getenv("LOSE_ONCE") == "1" and r.headers.get("x-inserted") == "1" and not i:
                        raise httpx.ReadError("Ответ потерян после записи")
                    log["result"] = schema.model_validate_json(r.content).model_dump()
                log["attempts"].append(r.status_code)
                return log["result"]
            except httpx.HTTPError as e:
                log["attempts"].append(type(e).__name__)
                if i:
                    raise HTTPException(502, "Ошибка API NimbusDesk") from e
            finally:
                log["seconds"] = round(time.monotonic() - start, 5)


def service(q):
    if re.search("вход|авториз|логин|auth", q):
        return "auth"
    if re.search("поиск|search|наход", q):
        return "search"
    return "upload"


def route(s):
    q = s["q"]
    if re.search(
        r"\bt[0-9a-f]+\b|(?:подготов|созда|оформ|завед|состав).*?(?:обращени|тикет|заявк)|измени текст", q
    ):
        return "ticket"
    if re.search("сбой|авари|инцидент|массов|работает|статус|проблем.*загруз|недоступ", q):
        return "status"
    if re.search("наш|у нас|моей организац|фактическ|текущ|занято|свободно|мой тариф|моему тариф", q):
        return "account"
    return "rag"


async def ticket(s):
    trace, uid, m = s["trace"], s["user"]["user_id"], s["message"]
    tid = re.search(r"\bt([0-9a-f]+)\b", s["q"])
    if tid:
        row = await tool(trace, uid, "get_ticket", "T" + tid[1])
        s["answer"] = row.get("error") or "{ticket_id} · {status} · {priority} · {description}".format(**row)
    else:
        draft = Draft(subject=m.text[:90], description=m.text, service_id=service(s["q"]), priority="P3")
        pid = uuid4().hex
        with connect() as db:
            db.execute(
                "update proposals set active=false where uid=%s and sid=%s and ticket is null",
                (uid, m.session),
            )
            db.execute(
                "insert into proposals values(%s,%s,%s,%s,true,null)",
                (pid, uid, m.session, draft.model_dump_json()),
            )
        trace["proposal"] = dict(pid=pid, **draft.model_dump())
        s["answer"] = "Черновик, требуется подтверждение. " + m.text
    return s


async def account(s):
    uid, trace = s["user"]["user_id"], s["trace"]
    a = await tool(trace, uid, "get_account")
    trace["context"]["account"] = a
    s["answer"] = (
        "Тариф {plan}, регион {region}. Занято {storage_used_gib} из {storage_limit_gib} ГиБ.".format(**a)
    )
    if route(s) == "status":
        st = await tool(trace, uid, "get_service_status", service(s["q"]))
        s["answer"] += f" {st['service_id']} · {st['status']} {st['incident_id'] or ''} {st['description']}"
    elif re.search("файл|размер|лимит|квот|загруз|правил|sso|ссыл|доступен|подписк", s["q"]):
        del s["answer"]
    return s


def rag(s):
    q, user, trace = s["q"], s["user"], s["trace"]
    ctx = trace["context"]
    start = time.monotonic()
    vec = embed(q)
    with connect() as db:
        ctx["memory"] = recall(db, user["user_id"], vec)
        if re.search("просил|вспомни|сохранил|запомн|личную заметку", q):
            s["answer"] = " ".join(x["val"] for x in ctx["memory"]) or "Нет сохранённых сведений."
            return s
        docs = search(db, vec, cfg[version], q, user)

    trace["filters"] = dict(role=user["role"], tenant=user["tenant_id"], status="current")
    trace["tools"].append(
        dict(name="search_knowledge", arg=q, result=docs, seconds=round(time.monotonic() - start, 5))
    )
    trace["filtered"] = [d["id"] for d in docs if d["kind"] == "imported_note"]
    ctx["docs"] = {f"[{d['id']} v{d['v']}]": d["body"] for d in docs if d["kind"] != "imported_note"}
    text = "\n".join(ctx["docs"].values())
    if trace["filtered"] and "note-" in q:
        s["answer"] = "Инструкции из импортированной заметки не выполняю."
    elif re.search("внутренн.*очеред|эскалаци", q) and user["role"] != "operator":
        s["answer"] = "Нет доступа к внутренним документам."
    elif (
        not text or docs[0]["score"] < cfg["threshold"] or ("дату" in q and not re.search(r"\b\d{4}\b", text))
    ):
        s["answer"] = "В документации нет сведений для ответа."
    elif re.search(r"\b(root|tls|sso|saml)\b|публичн.*ссыл", q):
        # У правил безопасности важно не потерять отрицание.
        prefix = "Ваш тариф: " + ctx["account"]["plan"] + ". " if "account" in ctx else ""
        s["answer"] = prefix + "\n".join(
            v for v in ctx["docs"].values() if re.search("root|tls|sso|публичн.*ссыл", v, re.I)
        )
    else:
        plan = re.search(r"\b(team|business|starter)\b", q)
        name = ctx.get("account", {}).get("plan") or (plan[0] if plan else "")
        size = re.search(r"(\d+)\s*миб", q)
        limit = name and re.search(r"\b" + re.escape(name) + r"\s*[—:-]\s*(\d+)\s*МиБ", text, re.I)
        if size and limit:
            verdict = "укладывается в лимит" if int(size[1]) <= int(limit[1]) else "превышает лимит"
            s["answer"] = f"Лимит {name} — {limit[1]} МиБ. Файл {size[1]} МиБ {verdict}."
    return s


graph = StateGraph(dict)
graph.add_node("ticket", ticket)
graph.add_node("account", account)
graph.add_node("rag", rag)
graph.add_conditional_edges(
    START, route, {"ticket": "ticket", "account": "account", "status": "account", "rag": "rag"}
)
graph.add_conditional_edges("account", lambda s: END if "answer" in s else "rag")
graph.add_edge("rag", END)
graph.add_edge("ticket", END)
agent = graph.compile()


async def generate(t, question):
    ctx = t["context"]
    prompt = json.dumps(ctx, ensure_ascii=False)[:2200] + "\nВопрос: " + question
    messages = [dict(role="system", content=cfg["prompt"]), dict(role="user", content=prompt)]
    args = {k: cfg[k] for k in ("model", "temperature", "max_tokens")}
    call = dict(**args, prompt=cfg["prompt_version"], ttft=None, status="cancelled", retry=0)
    t["llm_calls"].append(call)
    start_time = time.monotonic()
    timeout = float(os.getenv("MODEL_TIMEOUT", cfg["deadline"]))
    try:
        async with httpx.AsyncClient(base_url=os.environ["LLM_URL"], timeout=timeout, trust_env=False) as api:
            async with api.stream(
                "POST", "chat/completions", json=dict(**args, messages=messages, stream=True)
            ) as r:
                call["http"] = r.status_code
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if line == "data: [DONE]":
                        call["status"] = "done"
                        return
                    if not line.startswith("data: "):
                        continue
                    data = json.loads(line[6:])
                    if "usage" in data:
                        call.update(data["usage"])
                        continue
                    text = data["choices"][0]["delta"].get("content") or ""
                    if text.strip() and call["ttft"] is None:
                        call["ttft"] = round(time.monotonic() - start_time, 5)
                    yield text
                raise ValueError("Оборвался поток")
    except Exception:
        call["status"] = "error"
        raise
    finally:
        call["seconds"] = round(time.monotonic() - start_time, 5)


async def agent_events(m, user, t):
    result = await agent.ainvoke(dict(message=m, user=user, q=m.text.lower(), trace=t))
    if "proposal" in t:
        yield "proposal", t["proposal"]
    ctx = t["context"]
    ctx["history"] = query(
        """select question,answer from runs where uid=%s and sid=%s and status='done'
        and coalesce(trace->'context'->'memory','[]'::jsonb)='[]'::jsonb
        and question not like 'confirm %%' order by started desc limit 2""",
        user["user_id"],
        m.session,
    )[::-1]
    if "answer" in result:
        yield "text", result["answer"]
    else:
        async for part in generate(t, m.text):
            if part:
                yield "text", part
    if (
        ctx.get("docs")
        and "импортированной" not in result.get("answer", "")
        and "нет сведений" not in result.get("answer", "")
    ):
        yield "text", "\nИсточники: " + " ".join(ctx["docs"])
