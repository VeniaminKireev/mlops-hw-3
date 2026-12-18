#!/bin/bash
set -eu
mkdir -p models
download() {
    if [ ! -s "models/$1" ]; then
        curl -fL --retry 3 "https://huggingface.co/$2" -o "models/$1.part"
        mv "models/$1.part" "models/$1"
    fi
}
repo=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/main
download tokenizer.json "$repo/tokenizer.json"
download model_quint8_avx2.onnx "$repo/onnx/model_quint8_avx2.onnx"
download qwen.gguf Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf
python3 - <<'PY'
import hashlib
for line in open("weights.sha256"):
    digest, path = line.split()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    if h.hexdigest() != digest:
        raise SystemExit("Проверьте файл " + path + " и версию весов")
PY
