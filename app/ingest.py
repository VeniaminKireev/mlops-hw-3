import json
from functools import lru_cache
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer
from app.db import connect, init


@lru_cache
def encoder():
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 2
    tok = Tokenizer.from_file("models/tokenizer.json")
    tok.enable_truncation(max_length=128)
    return tok, ort.InferenceSession("models/model_quint8_avx2.onnx", opt)


def embed(text):
    tok, model = encoder()
    x = tok.encode(text)
    data = {
        "input_ids": [x.ids],
        "attention_mask": [x.attention_mask],
        "token_type_ids": [x.type_ids],
    }
    out = model.run(
        None,
        {i.name: np.array(data[i.name], dtype=np.int64) for i in model.get_inputs()},
    )[0]
    return str(out[0].mean(axis=0).tolist())


def seed(rows=None):
    if rows is None:
        rows = [json.loads(line) for line in open("data/knowledge.jsonl")]
    with connect() as c:
        c.execute("delete from docs")
        for d in rows:
            if d["status"] != "current":
                continue
            for i in range(0, len(d["text"]), 320):
                part = d["text"][i : i + 320]
                c.execute(
                    "insert into docs values(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        d["document_id"],
                        d["version"],
                        i // 320,
                        d["title"],
                        part,
                        d["source_kind"],
                        embed(d["title"] + " " + part),
                        d["scope"],
                        d.get("tenant_id"),
                    ),
                )


def search(c, vec, k, q="", user=None):
    import re

    user = user or {}
    code = re.search(r"note-\d+|\b(?:sso|saml|tls|root|linux|429)\b", q)
    return c.execute(
        """select id,v,chunk,body,kind,scope,tenant,1-(emb <=> %s::vector) as score
       from docs where scope='public' or (tenant=%s and (scope='tenant' or (scope='operator' and %s)))
       order by position(%s in lower(body))>0 desc,
                (scope='tenant' and %s and body ilike '%%ссыл%%') desc,
                score desc,id,chunk limit %s""",
        (
            vec,
            user.get("tenant_id"),
            user.get("role") == "operator",
            code[0].lower() if code else "",
            "ссыл" in q,
            k,
        ),
    ).fetchall()


def recall(c, uid, vec):
    return c.execute(
        """select name,val,v from memory where uid=%s and not deleted
       order by emb <=> %s::vector limit 2""",
        (uid, vec),
    ).fetchall()


def rebuild():
    with connect() as c:
        for x in c.execute("select uid,name,val,v from memory where not deleted").fetchall():
            c.execute(
                "update memory set emb=%s where uid=%s and name=%s and v=%s and not deleted",
                (embed(x["name"] + " " + x["val"]), x["uid"], x["name"], x["v"]),
            )


if __name__ == "__main__":
    init()
    seed()
