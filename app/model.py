import json, threading
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from llama_cpp import Llama

app = FastAPI()
model = Llama(
    model_path="models/qwen.gguf",
    chat_format="chatml",
    n_ctx=4096,
    n_threads=4,
    n_threads_batch=4,
    verbose=False,
)
lock = threading.Lock()


@app.get("/v1/models")
def health():
    return {"model": "Qwen2.5-0.5B-Instruct"}


@app.post("/v1/chat/completions")
def generate(body: dict):
    def stream():
        with lock:
            answer = ""
            for part in model.create_chat_completion(
                messages=body["messages"],
                temperature=body["temperature"],
                max_tokens=body["max_tokens"],
                stream=True,
            ):
                answer += part["choices"][0]["delta"].get("content") or ""
                yield "data: " + json.dumps(part) + "\n\n"
            count = lambda s: len(model.tokenize(s.encode(), add_bos=False))
            usage = dict(
                input_tokens=count(
                    "".join(
                        "<|im_start|>" + m["role"] + "\n" + m["content"] + "<|im_end|>\n"
                        for m in body["messages"]
                    )
                    + "<|im_start|>assistant\n"
                ),
                output_tokens=count(answer),
            )
            yield "data: " + json.dumps({"usage": usage}) + "\n\n"
            yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")
