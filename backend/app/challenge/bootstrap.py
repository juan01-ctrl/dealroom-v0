import os
import sys

import httpx

DEFAULT_LOCAL_MODEL = "qwen3:4b"
DEFAULT_LOCAL_DIGEST = "359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"
# The warm-up loads Qwen3 into memory. On an M4 that took 25 to 31 s, but the earlier audit's
# slower-CPU run failed a 90 s deadline. A slow load is not a broken model, so the warm-up waits
# up to 300 s and tries once more before failing startup with a clear message.
WARMUP_TIMEOUT_SECONDS = int(os.getenv("WARMUP_TIMEOUT_SECONDS", "300"))
WARMUP_ATTEMPTS = 2


def prepare_local_model(client: httpx.Client, model: str) -> None:
    installed = client.post("/api/show", json={"model": model})
    if installed.status_code == 404:
        client.post("/api/pull", json={"model": model, "stream": False}).raise_for_status()
    else:
        installed.raise_for_status()

    if model == DEFAULT_LOCAL_MODEL:
        listed = client.get("/api/tags")
        listed.raise_for_status()
        digest = next(
            (item.get("digest") for item in listed.json()["models"] if item["name"] == model),
            None,
        )
        if digest != DEFAULT_LOCAL_DIGEST:
            message = (
                f"Qwen3 manifest digest for {model} is {digest or 'missing'}, not the evaluated "
                f"{DEFAULT_LOCAL_DIGEST}. The app will run; evaluation results may differ."
            )
            if os.getenv("STRICT_MODEL_DIGEST") == "1":
                raise RuntimeError(message)
            print(f"WARNING {message}", file=sys.stderr, flush=True)

    for attempt in range(1, WARMUP_ATTEMPTS + 1):
        print(
            f"Loading {model} into memory (attempt {attempt}, up to {WARMUP_TIMEOUT_SECONDS} s)",
            file=sys.stderr,
            flush=True,
        )
        try:
            reply = client.post(
                "/api/generate",
                json={
                    "model": model,
                    "prompt": "Reply with OK.",
                    "think": False,
                    "stream": False,
                    "keep_alive": -1,
                    "options": {"num_ctx": 4096, "num_predict": 8, "temperature": 0},
                },
                timeout=httpx.Timeout(WARMUP_TIMEOUT_SECONDS, connect=5),
            )
            break
        except httpx.ReadTimeout:
            # Ollama keeps loading after the client gives up, so a second attempt resumes the load.
            if attempt == WARMUP_ATTEMPTS:
                raise RuntimeError(
                    f"{model} did not load within {WARMUP_ATTEMPTS} x {WARMUP_TIMEOUT_SECONDS} s. "
                    "Give Docker more CPU or memory, raise WARMUP_TIMEOUT_SECONDS, or use "
                    "MODEL_PROVIDER=claude."
                ) from None
    reply.raise_for_status()
    if reply.json().get("done") is not True:
        raise RuntimeError("Ollama did not complete the readiness generation.")


def main() -> None:
    provider = os.getenv("MODEL_PROVIDER", "local")
    if provider == "claude":
        if os.getenv("CLAUDE_CONFIGURED") != "yes":
            raise SystemExit("Set ANTHROPIC_API_KEY to use Claude.")
        return
    if provider != "local":
        raise SystemExit("MODEL_PROVIDER must be local or claude.")
    with httpx.Client(
        base_url=os.getenv("OLLAMA_URL", "http://ollama:11434"), timeout=httpx.Timeout(600, connect=5)
    ) as client:
        prepare_local_model(client, os.getenv("LOCAL_MODEL", DEFAULT_LOCAL_MODEL))


if __name__ == "__main__":
    main()
