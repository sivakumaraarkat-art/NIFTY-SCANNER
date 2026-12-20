"""List models exposed by an OmniRoute instance."""

import argparse
import getpass
import json
import os
import sys
from collections import defaultdict
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def get_models(base_url, api_key, timeout):
    url = f"{base_url.rstrip('/')}/v1/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OmniRoute returned HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not connect to OmniRoute at {url}: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read a valid model listing from {url}: {exc}") from exc

    models = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise RuntimeError("Unexpected response from /v1/models: expected a JSON object with a 'data' list.")
    if any(not isinstance(model, dict) or not isinstance(model.get("id"), str) for model in models):
        raise RuntimeError("Unexpected model entry from /v1/models: each model must have a string 'id'.")
    return models


def provider_for(model):
    provider = model.get("provider")
    if isinstance(provider, dict):
        provider = provider.get("name") or provider.get("id")
    if isinstance(provider, str) and provider.strip():
        return provider.strip()

    model_id = model["id"]
    if "/" in model_id:
        return model_id.split("/", 1)[0]

    owner = model.get("owned_by")
    return owner.strip() if isinstance(owner, str) and owner.strip() else "unknown"


def main():
    parser = argparse.ArgumentParser(
        description="List and group models exposed by an OmniRoute instance."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("OMNIROUTE_BASE_URL", "http://localhost:20128"),
        help="OmniRoute server URL (default: OMNIROUTE_BASE_URL or http://localhost:20128).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20,
        help="Request timeout in seconds (default: 20).",
    )
    parser.add_argument(
        "--output",
        help="Optional path to save the complete model response as JSON.",
    )
    args = parser.parse_args()

    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero.")

    try:
        api_key = os.getenv("OMNIROUTE_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
        if not api_key:
            api_key = getpass.getpass("OmniRoute API key (input hidden; press Enter to skip): ")
        models = get_models(args.base_url, api_key or None, args.timeout)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    grouped = defaultdict(list)
    for model in models:
        grouped[provider_for(model)].append(model["id"])

    print(f"OmniRoute models: {len(models)} across {len(grouped)} provider groups")
    for provider in sorted(grouped, key=str.casefold):
        model_ids = sorted(grouped[provider], key=str.casefold)
        print(f"\n{provider} ({len(model_ids)})")
        for model_id in model_ids:
            print(f"  {model_id}")

    if args.output:
        with open(args.output, "w", encoding="utf-8") as output_file:
            json.dump({"models": models}, output_file, indent=2, ensure_ascii=False)
            output_file.write("\n")
        print(f"\nFull model metadata saved to {args.output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
