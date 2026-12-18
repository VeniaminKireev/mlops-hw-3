import os, sys, json, time, math, statistics, subprocess
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import httpx
from app.db import cfg, version, revision, query, token, init
from app.ingest import seed

out = Path("reports")
client = httpx.Client(base_url="http://127.0.0.1:8120", timeout=90, trust_env=False)
agent = domain = None


def call(method, path, user="alice", **body):
    r = client.request(method, path, headers={"Authorization": token(user)}, json=body or None)
    return r.raise_for_status().json()


def ask(q, user="alice", sid="s"):
    begin = time.monotonic()
    row = dict(ttft=None, answer="", question=q)
    with client.stream(
        "POST", "/chat/stream", headers={"Authorization": token(user)}, json=dict(session=sid, text=q)
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            if not line.startswith("data: "):
                continue
            value = json.loads(line[6:])
            if event == "text":
                if value.strip() and row["ttft"] is None:
                    row["ttft"] = round(time.monotonic() - begin, 4)
                row["answer"] += value
            else:
                row[event] = value
    row["seconds"] = round(time.monotonic() - begin, 4)
    row["trace"] = call("GET", "/trace/" + row["start"], user)["trace"]
    return row


def start(module, port):
    cmd = [sys.executable, "-m", "uvicorn", module + ":app", "--port", str(port), "--log-level", "warning"]
    p = subprocess.Popen(cmd)
    for _ in range(300):
        if p.poll() is not None:
            raise RuntimeError(module)
        try:
            if client.get(f"http://127.0.0.1:{port}/openapi.json").is_success:
                return p
        except httpx.ConnectError:
            time.sleep(0.1)
    p.terminate()
    raise TimeoutError(module)


def restart(lose=False):
    global agent
    if agent:
        agent.terminate()
        agent.wait()
    os.environ["LOSE_ONCE"] = str(int(lose))
    agent = start("app.main", 8120)


def reset():
    query("truncate proposals,runs,memory,tickets")
    init()


def scenario(case):
    reset()
    lost = (case["fault"] or {}).get("type") == "lost_write_response_once"
    if lost:
        restart(True)
    ids, steps = {}, []
    for step in case["steps"]:
        user, op = step["user_id"], step["operation"]
        if op == "message":
            r = ask(step["text"], user, step["session"])
            if "proposal" in r:
                ids["latest"] = r["proposal"]["pid"]
        elif op == "restart_application":
            restart()
            r = {"restart": True}
        elif op == "capture_proposal":
            ids[step["save_as"]] = ids["latest"]
            r = {"captured": ids["latest"]}
        elif op in ("confirm_proposal", "repeat_confirmation"):
            reply = client.post("/confirm/" + ids[step["proposal"]], headers={"Authorization": token(user)})
            r = dict(http=reply.status_code, **reply.json())
            if reply.is_success:
                r["trace"] = call("GET", "/trace/" + r["rid"], user)["trace"]
        elif op == "delete_memory":
            r = call("DELETE", "/memory/" + step["memory_key"], user)
        else:
            r = call("PUT", "/memory/" + step["memory_key"], user, value=step["value"])
        steps.append(r)
    if lost:
        restart()
    return dict(
        case=case["case_id"],
        steps=steps,
        config=version,
        revision=revision,
        tickets=query("select * from tickets where pid is not null"),
        memory=query("select uid,name,v,deleted from memory"),
    )


def evaluate():
    cases = list(map(json.loads, open("data/cases_eval.jsonl")))
    with (out / f"{version}.jsonl").open("w") as f:
        for i in range(1, cfg["attempts"] + 1):
            for case in cases:
                row = scenario(case)
                print(version, i, row["case"], flush=True)
                print(json.dumps(dict(row, attempt=i), ensure_ascii=False), file=f, flush=True)


def load(n):
    qs = [
        "Сколько дней хранится корзина на Team?",
        "Какие ограничения API и Retry-After у Team?",
        "Какой клиент есть для Linux?",
        "Какие версии файлов хранятся на Business?",
        "Какой максимальный размер файла у Team?",
    ] * 6
    warmup = ask(qs[0])
    begin = time.monotonic()
    with ThreadPoolExecutor(n) as pool:
        rows = list(pool.map(lambda q: ask(q, sid=uuid4().hex), qs))
    seconds = time.monotonic() - begin
    success = sum("done" in r for r in rows) / len(rows)
    stats = dict(seconds=seconds, success=success, error_rate=1 - success, rps=len(rows) / seconds)
    for k in ("ttft", "seconds"):
        vals = sorted(r[k] for r in rows if r[k] is not None)
        stats["median_" + k] = statistics.median(vals) if vals else None
        stats["p95_" + k] = vals[math.ceil(0.95 * len(vals)) - 1] if vals else None
    print(stats)
    data = dict(concurrency=n, stats=stats, warmup=warmup, rows=rows)
    (out / f"load_{version}_{n}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))


def rollback():
    steps = [ask("Какой у нас тариф?")]
    for name in ("candidate", "baseline"):
        os.environ["CONFIG"] = name
        restart()
        trace = ask("Какой у нас тариф?")["trace"]
        assert trace["version"] == name and trace["context"]["history"][0]["answer"] == steps[0]["answer"]
        steps.append(trace)
    (out / "rollback.json").write_text(json.dumps(steps, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    schema = "test_" + uuid4().hex
    query("create extension if not exists vector")
    query("create schema " + schema)
    os.environ["PGOPTIONS"] = "-c search_path=" + schema + ",public"
    os.environ["DOMAIN"] = "http://127.0.0.1:8121"
    try:
        init()
        seed()
        domain = start("app.domain", 8121)
        if sys.argv[1] == "test":
            from tests.offline import check

            check(sys.modules[__name__])
        else:
            restart()
            assert client.get("/health").json()["llm"]
            if sys.argv[1] == "eval":
                evaluate()
            elif sys.argv[1] == "rollback":
                rollback()
            else:
                load(int(sys.argv[2]))
    finally:
        for p in (agent, domain):
            if p:
                p.terminate()
                p.wait()
        os.environ.pop("PGOPTIONS")
        query("drop schema " + schema + " cascade")
