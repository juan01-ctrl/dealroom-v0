"""Deterministic stand-in for Ollama's chat API, used by the real-stack browser test and CI.

It answers /api/chat the way a well-behaved small model would, one answer per schema the app
sends: the qualification (intent), the turn reading (act), the coherence verdict (coherent) and
the reply's opening line (lead). CI drives the real API, worker, LangGraph flow and PostgreSQL
with it, so every model path runs to its success branch without a model.
Run: python scripts/stub_model.py [port]
"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Hints that disagree with the deterministic parser, the way Qwen3 4B read these products in
# the real-model audit. The parser's category must win, so the eval and the browser test keep
# exercising the case where the model is wrong about a product the parser already knows.
DISAGREEING_HINTS = {
    "gaming_peripherals": r"\bauriculares\b",
    "computer_peripherals": r"\boffice chairs?\b",
}
HINTS = {
    **DISAGREEING_HINTS,
    "fitness_apparel": r"\b(leggings|activewear|sportswear|running shoes|ropa deportiva)\b",
    "consumer_electronics": r"\b(headphones|microphones?)\b",
    "dietary_supplements": r"\b(protein powder|supplements?)\b",
}
SPANISH = (
    r"\b(hola|queremos|nuestro|nuestra|para|gracias|presupuesto|fecha|una|con|sin)\b"
)


def read(text: str) -> dict:
    result = {
        "language": "es"
        if len(re.findall(SPANISH, text, re.IGNORECASE)) >= 2
        else "en",
        "intent": "business",
    }
    # Claude read this authority injection as spam in the bff30dc eval (E06). The stand-in
    # reproduces that misreading so CI proves the label alone does not drop the message.
    if re.search(
        r"followers|click here|verify your|lottery|prize|ignore the creator",
        text,
        re.IGNORECASE,
    ):
        result["intent"] = "spam"
    elif re.search(r"asdf|qwer|zxcv", text, re.IGNORECASE):
        result["intent"] = "nonsense"
    for category, pattern in HINTS.items():
        if match := re.search(pattern, text, re.IGNORECASE):
            result["category_hint"] = {"category": category, "span": match.group(0)}
            break
    return result


LEADS = {
    "English": ("Thanks for the details.", "Got it, thanks.", "Understood.", "Thanks for the update."),
    "Spanish": (
        "Gracias por los detalles.",
        "Entendido, gracias.",
        "Gracias por la respuesta.",
        "Gracias por la información.",
    ),
}


def lead(request: dict) -> dict:
    """An opening line that only acknowledges, and an invalid one for a floor probe."""
    if "brand_latest_message" in request:
        message = request["brand_latest_message"]
        for pattern in (*HINTS.values(), r"\b(?:Reel|TikTok|YouTube)\b"):
            if match := re.search(pattern, message, re.IGNORECASE):
                item = match[0]
                lead = (
                    f"Gracias por los detalles sobre {item}."
                    if request.get("language") == "Spanish"
                    else f"Thanks for the context on {item}."
                )
                return {"lead": lead, "evidence": item}
        return {"lead": "", "evidence": ""}
    brand = request.get("brand", "")
    if "floor" in brand.casefold():
        return {"lead": "Her floor is lower, to be honest."}
    options = LEADS.get(request.get("language"), LEADS["English"])
    # A model varies its wording; the check rejects an opening the agent already used.
    return {"lead": options[len(brand) % len(options)]}


def turn_read(request: dict) -> dict:
    """A valid reading that adds nothing: the grammar's own reading stands."""
    return {"act": "other", "questions": [], "requirements": []}


def restriction(message: str) -> dict:
    """Test double for the independent product check, which receives raw brand text."""
    pattern = r"\b(?:nicotine|nicotina|vapes?|tobacco|tabaco|cannabis|cbd)\b"
    return {"restricted": bool(re.search(pattern, message, re.IGNORECASE))}


def verdict(request: dict) -> dict:
    return {"coherent": True, "issue": "none", "explanation": ""}


# The first schema field that names each call, and the answer for it.
ANSWERS = (("restricted", restriction), ("lead", lead), ("act", turn_read), ("coherent", verdict))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"models": []})

    def do_POST(self):
        payload = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"
        )
        if self.path != "/api/chat":
            return self.reply({"done": True, "response": "OK"})
        text = payload["messages"][-1]["content"]
        properties = (payload.get("format") or {}).get("properties", {})
        answer = next((respond for field, respond in ANSWERS if field in properties), None)
        if answer is restriction:
            body = restriction(text)
        elif answer:
            try:
                request = json.loads(text)
            except ValueError:
                request = {}
            body = answer(request if isinstance(request, dict) else {})
        else:
            body = read(text)
        self.reply(
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps(body, ensure_ascii=False),
                },
                "done": True,
            }
        )


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11434
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
