"""Launch TenantGuard on the loopback interface."""

import argparse
from pathlib import Path

import uvicorn

from .app import DEFAULT_DB, create_app


def main():
    parser = argparse.ArgumentParser(description="Run the local TenantGuard dashboard")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--model", help="Name of an installed local Ollama model")
    args = parser.parse_args()
    uvicorn.run(create_app(db_path=args.db, model=args.model), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
