"""Launch an operator-provisioned worker without putting credentials on the command line."""

import argparse
import asyncio
from importlib import import_module

from sprout_ext.host.worker import Worker


async def serve(worker: Worker, once: bool) -> None:
    while True:
        result = await worker.run_once()
        if once:
            return
        if result is None:
            await asyncio.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a configured Extension worker")
    parser.add_argument("factory", help="trusted Python module:factory returning a configured Worker")
    parser.add_argument("--once", action="store_true", help="poll once and exit")
    args = parser.parse_args()
    module, sep, name = args.factory.partition(":")
    if not sep or not name.isidentifier():
        parser.error("expected module:factory")
    asyncio.run(serve(getattr(import_module(module), name)(), args.once))


if __name__ == "__main__":
    main()
