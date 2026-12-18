"""Локальный просмотр сохранённых трасс без сторонних сервисов."""

import json
from html import escape
from pathlib import Path

root = Path("reports")
rows = list(map(json.loads, (root / "baseline.jsonl").read_text().splitlines()))
examples = [
    rows[0]["steps"][0],
    rows[7]["steps"][0],
    rows[16],
    json.loads((root / "cancel.json").read_text()),
]
(root / "traces.json").write_text(json.dumps(examples, ensure_ascii=False, indent=2))
html = """<!doctype html><meta charset="utf-8"><title>NimbusDesk · Трассы</title>
<style>body{font:16px system-ui;max-width:980px;margin:40px auto;color:#172944;padding:0 12px}
input{width:90%;padding:12px;border:1px solid #98acbc;border-radius:6px}
summary{cursor:pointer;padding:12px 0;border-bottom:1px solid #dae2e8}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eff5fa;padding:16px}
h1{font-size:26px}b{color:#076858}</style>
<h1>NimbusDesk · Трассы проверки</h1>
<input placeholder="Поиск по ID, вопросу, инструменту или статусу" oninput="for(let d of document.querySelectorAll('details'))d.hidden=!d.textContent.toLowerCase().includes(this.value.toLowerCase())">
<p>Сначала четыре примера из отчёта, далее все оценочные попытки.</p>"""


def item(label, x):
    return (
        "<details><summary>"
        + escape(label)
        + "</summary><pre>"
        + escape(json.dumps(x, ensure_ascii=False, indent=2))
        + "</pre></details>"
    )


for title, ex in zip(
    ["Ответ с источником", "Тариф и авария", "Потеря ответа и повтор", "Отмена потока"],
    examples,
):
    html += item(title, ex)
for version in ("baseline", "candidate"):
    html += "<h2>" + version + "</h2>"
    for x in map(json.loads, open(root / (version + ".jsonl"))):
        title = next(s["question"] for s in x["steps"] if "question" in s)
        html += item(f"{x['case']} · {x['attempt']} · {title}", x)
(root / "traces.html").write_text(html)
