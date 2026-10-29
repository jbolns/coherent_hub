"""Ollama Resilient Model Puller.

This module streams weights from a local Ollama API instance with retry logic,
handling connection drops and layer retries on unstable networks.
"""

import json
import time

import requests  # intentionally undeclared in pyproject.toml; provided transitively by google-genai

###################
# MODEL SELECTION #
###################
MODELS_TO_PULL = [
    "qwen2.5:14b",
    #"qwen2.5-coder:14b",
    "deepseek-coder-v2:16b"
]

###############
# API DETAILS #
###############
OLLAMA_API_BASE = "http://localhost:11434"


##################
# BUSINESS LOGIC #
##################
def pull_model_with_retry(
    model_name: str, max_retries: int = 100, stall_timeout_sec: int = 20
) -> bool:
    """Streams model weights from Ollama's API with active stall-detection logic.

    Connects to the Ollama POST /api/pull endpoint and streams JSON events.
    If the progress stops advancing or oscillates due to silent socket drops,
    it forcibly terminates the HTTP session and retries to trigger a fresh
    download attempt from disk cache.

    Args:
        model_name: The tag/identifier of the target model (e.g., 'llama3.1:8b').
        max_retries: Maximum number of connection retry attempts before failing.
        stall_timeout_sec: Seconds without byte progress before aborting session.

    Returns:
        True if the model was fully downloaded or verified, False otherwise.
    """
    url = f"{OLLAMA_API_BASE}/api/pull"
    payload = {"name": model_name, "stream": True}

    print("\n==========================================")
    print(f"Starting resilient pull for: {model_name}")
    print("==========================================")

    attempt = 0
    max_completed_per_digest = {}

    while attempt < max_retries:
        attempt += 1
        last_progress_time = time.time()

        try:
            # Short read timeout ensures iter_lines wakes up to check time thresholds
            response = requests.post(url, json=payload, stream=True, timeout=(10, 15))
            response.raise_for_status()

            for line in response.iter_lines(chunk_size=1):
                if line:
                    data = json.loads(line.decode("utf-8"))
                    status = data.get("status", "")
                    digest = data.get("digest", "")[:12]
                    completed = data.get("completed", 0)
                    total = data.get("total", 0)

                    if total > 0 and digest:
                        previous_max = max_completed_per_digest.get(digest, 0)

                        if completed > previous_max:
                            max_completed_per_digest[digest] = completed
                            last_progress_time = time.time()

                        # Stall detection: abort session if no net progress made recently
                        if time.time() - last_progress_time > stall_timeout_sec:
                            print(
                                f"\n[Attempt {attempt}/{max_retries}] Progress stalled on "
                                f"{digest} for >{stall_timeout_sec}s. Aborting session to reconnect..."
                            )
                            response.close()
                            break

                        pct = (completed / total) * 100
                        mb_done = completed / (1024 * 1024)
                        mb_total = total / (1024 * 1024)
                        print(
                            f"\r[{status}] {digest} -> {pct:.1f}% ({mb_done:.1f}/{mb_total:.1f} MB)",
                            end="",
                            flush=True,
                        )
                    else:
                        print(f"\r[{status}]", end="", flush=True)

                    if status == "success":
                        print(f"\nSuccessfully verified/downloaded {model_name}!")
                        return True

        except (requests.exceptions.RequestException, json.JSONDecodeError):
            print(
                f"\n[Attempt {attempt}/{max_retries}] Connection dropped/timed out. Reconnecting in 3s..."
            )
            time.sleep(3)

    print(f"\nFailed to pull {model_name} after {max_retries} attempts.")
    return False


def main() -> None:
    """Iterates over the defined model targets and executes resilient pulls."""
    for model in MODELS_TO_PULL:
        success = pull_model_with_retry(model)
        if not success:
            print(f"Aborting pull loop due to failure on {model}")
            break


if __name__ == "__main__":
    main()
