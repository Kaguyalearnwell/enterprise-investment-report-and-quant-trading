"""Start the read-only dashboard: `python -m backend.api [--port 8000]`.

Calls uvicorn programmatically, so it does not depend on the `uvicorn` command-line launcher
(which has failed to parse its arguments on some Windows PowerShell setups).
Binds to 127.0.0.1 only: the dashboard is reachable from this computer, not from the network.
"""
import argparse

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m backend.api")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    print(f"Dashboard: http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    uvicorn.run("backend.api.app:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
