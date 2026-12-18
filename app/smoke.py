import os, sys, json, httpx
from app.db import token

cmd, *args = sys.argv[1:]
headers = {"Authorization": token(os.getenv("AS_USER", "alice"))}
with httpx.Client(base_url="http://127.0.0.1:8000", headers=headers, timeout=90, trust_env=False) as c:
    if cmd == "chat":
        with c.stream("POST", "/chat/stream", json=dict(session=args[0], text=args[1])) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                if line.startswith("data: "):
                    v = json.loads(line[6:])
                    if event == "text":
                        print(v, end="", flush=True)
                    else:
                        print("\n", event, v)
    else:
        if cmd == "traces":
            r = c.get("/traces")
        elif cmd == "remember":
            r = c.put("/memory/" + args[0], json={"value": args[1]})
        elif cmd == "forget":
            r = c.delete("/memory/" + args[0])
        elif cmd == "confirm":
            r = c.post("/confirm/" + args[0])
        elif cmd == "trace":
            r = c.get("/trace/" + args[0])
        else:
            r = c.get("/health")
        print(json.dumps(r.json(), ensure_ascii=False, indent=2))
        r.raise_for_status()
