"""PC가 Pi에서 받아쓴 한 문장을 발표 명령 하나로 바꾼다."""
import json
import sys
from pathlib import Path

import requests
from flask import Flask, abort, request

from decision_pages import validate_action

app = Flask(__name__)
PROMPTS = json.loads(Path(__file__).with_name("decision_prompts.json").read_text(encoding="utf-8"))
PORTS = {"kev": 18764, "gemma": 18763}

def kev_action(text, timeout=4):
    body = {"state": text, "questions": PROMPTS["kev"]}
    reply = requests.post("http://127.0.0.1:18764/v1/systemone", json=body, timeout=timeout)
    reply.raise_for_status()
    answers = reply.json()["answers"]
    action = answers["action"]["choice"]
    score = answers["action"]["probabilities"][action]
    if score >= 0.80 and answers["execute"]["noul"] >= 0.50:
        return action
    return "NONE"


def gemma_action(text, timeout=4):
    # 모델이 답으로 낼 수 있는 조합을 정해 둔다.
    choices = []
    for kind in ("discussion", "declined", "deferred", "ambiguous", "unsupported"):
        choices.append({"speech_act": kind, "action": "NONE"})
    for action in ("NEXT", "PREVIOUS", "GOTO"):
        choices.append({"speech_act": "immediate_request", "action": action})
    messages = [{"role": "system", "content": PROMPTS["gemma"]}, {"role": "user", "content": text}]
    allowed = [json.dumps(choice, separators=(",", ":")) for choice in choices]
    body = {"model": "team8-gemma-e4b", "messages": messages, "temperature": 0.0, "max_tokens": 32,
            "stream": False, "cache_prompt": True,
            "grammar": "root ::= " + " | ".join(json.dumps(option) for option in allowed)}
    reply = requests.post("http://127.0.0.1:18763/v1/chat/completions", json=body, timeout=timeout)
    reply.raise_for_status()
    result = json.loads(reply.json()["choices"][0]["message"]["content"])
    return result["action"] if result in choices else "NONE"


@app.post("/classify")
def classify():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    text = data.get("text")
    pages = data.get("page_count")
    model = data.get("model", "kev")
    if not isinstance(text, str) or len(text) > 2000 or type(pages) is not int or not 1 <= pages <= 9999:
        abort(400)
    if model not in ("gemma", "kev"):
        abort(400)
    action = "NONE"
    if text.strip():
        try:
            action = gemma_action(text) if model == "gemma" else kev_action(text)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            abort(503)
    return validate_action(text, pages, action)


@app.get("/health")
@app.get("/health/<model>")
def health(model="kev"):
    if model not in PORTS:
        abort(404)
    try:
        response = requests.get(f"http://127.0.0.1:{PORTS[model]}/health", timeout=2)
        if response.json().get("status") != "ok":
            abort(503)
    except (requests.RequestException, ValueError):
        abort(503)
    return {"service": "team8-voice", "model": model}


if __name__ == "__main__":
    if "--warmup" in sys.argv:
        for predict in (kev_action, gemma_action):
            print(predict.__name__, predict("Please go to slide twelve.", timeout=90))
    else:
        app.config["MAX_CONTENT_LENGTH"] = 16384
        app.run(host="127.0.0.1", port=18765, threaded=False)
