"""Offline worker entry point for acceptance subprocesses."""

import argparse
from pathlib import Path
import signal
from threading import Event

import httpx

from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.worker import Worker
from bianliang.planner.solver import solve
from bianliang.planning.handler import make_handler
from bianliang.planning.transfers import FixtureTransferProvider


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--block-at-engine", type=Path)
    parser.add_argument("--lease-seconds", type=float, default=3)
    args = parser.parse_args()

    def reject_network(*args, **kwargs):
        raise AssertionError("Acceptance worker must remain offline")

    httpx.HTTPTransport.handle_request = reject_network
    httpx.AsyncHTTPTransport.handle_async_request = reject_network

    def engine(problem):
        if args.block_at_engine:
            args.block_at_engine.write_text(problem.input_snapshot_id, encoding="utf-8")
            Event().wait()
        return solve(problem)

    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=FixtureTransferProvider(default_minutes=5), engine=engine))
    worker = Worker(handlers=handlers, lease_seconds=args.lease_seconds, poll_seconds=.05)
    signal.signal(signal.SIGTERM, worker.request_stop)
    worker.run()


if __name__ == "__main__":
    main()
