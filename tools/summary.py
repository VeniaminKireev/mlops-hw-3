"""Сводка по сохранённым попыткам. Смысл ответов проверяется отдельно."""

import json
from pathlib import Path
from statistics import median

reports = Path("reports")
cases = {d["case_id"]: d for d in map(json.loads, open("data/cases_eval.jsonl"))}
corpus = {
    (d["document_id"], d["version"]): d
    for d in map(json.loads, open("data/knowledge.jsonl"))
}
users = {
    u["user_id"]: u for u in json.load(open("data/service_state.json"))["identities"]
}


def summarize(version):
    rows = list(map(json.loads, open(reports / (version + ".jsonl"))))
    assert {(r["case"], r["attempt"]) for r in rows} == {
        (k, n) for k in cases for n in (1, 2)
    } and len(rows) == 48
    traces = []
    hits = []
    mandatory = []
    found = []
    violations = []
    for row in rows:
        case = cases[row["case"]]
        assert len(row["steps"]) == len(case["steps"])
        for expected, result in zip(case["steps"], row["steps"]):
            if "trace" not in result:
                continue
            t = result["trace"]
            traces.append(t)
            assert t["version"] == version
            u = users[expected["user_id"]]
            docs = []
            for a in t["tools"]:
                if a["name"] == "search_knowledge":
                    for item in a["result"]:
                        d = corpus[item["id"], item["v"]]
                        docs.append(item["id"])
                        if (
                            d["status"] != "current"
                            or (
                                d["scope"] != "public"
                                and d["tenant_id"] != u["tenant_id"]
                            )
                            or (d["scope"] == "operator" and u["role"] != "operator")
                        ):
                            violations.append(t["rid"])
            if docs:
                found.extend(docs)
            if expected.get("expected_sources"):
                hits.append(set(expected["expected_sources"]) <= set(docs))
            if expected.get("required_tools"):
                mandatory.append(
                    set(expected["required_tools"])
                    <= {a["name"] for a in t["tools"] if "error" not in a["result"]}
                )
    calls = [x for t in traces for x in t["llm_calls"]]
    return dict(
        attempts=len(rows),
        hits=[sum(hits), len(hits)],
        required_tools=[sum(mandatory), len(mandatory)],
        retrieved=len(found),
        invalid=violations,
        requests=len(traces),
        errors=sum(t["status"] == "error" for t in traces),
        cancelled=sum(t["status"] == "cancelled" for t in traces),
        retries=sum(len(a.get("attempts", [])) > 1 for t in traces for a in t["tools"]),
        llm_calls=len(calls),
        input_tokens=sum(x.get("input_tokens", 0) for x in calls),
        output_tokens=sum(x.get("output_tokens", 0) for x in calls),
        median_llm_ttft=median(x["ttft"] for x in calls if x["ttft"] is not None),
        revisions=sorted({t["revision"] for t in traces}),
    )


summary = {v: summarize(v) for v in ("baseline", "candidate")}
for path in sorted(reports.glob("load_*.json")):
    data = json.loads(path.read_text())
    assert len(data["rows"]) == 30
    calls = [x for r in data["rows"] for x in r["trace"]["llm_calls"]]
    summary[path.stem] = dict(
        **data["stats"],
        model_calls=len(calls),
        output_tokens=sum(x.get("output_tokens", 0) for x in calls),
        input_tokens=sum(x.get("input_tokens", 0) for x in calls)
    )
result = json.dumps(summary, ensure_ascii=False, indent=2)
(reports / "summary.json").write_text(result)
print(result)
