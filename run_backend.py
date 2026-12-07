"""Default launch for the local-only, single-worker Phase 06 backend."""

import argparse

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="本地端口，默认 8000")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口应在 1–65535 之间")
    uvicorn.run("backend_api:app", host="127.0.0.1", port=args.port, workers=1,
                proxy_headers=False, access_log=False, limit_concurrency=64,
                timeout_graceful_shutdown=5, http="h11")


if __name__ == "__main__":
    main()
