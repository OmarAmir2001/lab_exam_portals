"""Open the student kiosk in your own browser as one of the demo seats (local testing only).

The master knows a student PC only by its address, and a browser on this machine always connects
from 127.0.0.1, which is no seat. This relay listens on 127.0.0.1:<listen> and connects to the
master's portal port *from the seat's address*, so the master sees seat N:

    uv run python scripts/demo_kiosk.py --pc 127.0.0.11            # seat 1 of lab-101
    # then open http://127.0.0.1:28011/ in a browser

Stop it with Ctrl+C. One relay per seat (use a different --listen port for each).
"""

import argparse
import asyncio
import contextlib


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


async def relay(listen: int, portal_host: str, portal_port: int, pc: str) -> None:
    """Serve the relay until cancelled (also used by demo_up.py)."""

    async def handle(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            master_r, master_w = await asyncio.open_connection(
                portal_host, portal_port, local_addr=(pc, 0)
            )
        except OSError as exc:
            print(f"cannot reach the portal at {portal_host}:{portal_port} from {pc}: {exc}")
            client_w.close()
            return
        await asyncio.gather(_pipe(client_r, master_w), _pipe(master_r, client_w))

    server = await asyncio.start_server(handle, "127.0.0.1", listen)
    try:
        await server.serve_forever()
    finally:
        # An open kiosk tab keeps its connection open: drop it, or stopping would wait forever.
        server.close()
        server.abort_clients()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pc", required=True, help="the seat's PC address, e.g. 127.0.0.11")
    parser.add_argument("--portal", default="127.0.0.1:18101", help="the master's portal port")
    parser.add_argument("--listen", type=int, default=28011, help="local port for the browser")
    args = parser.parse_args()
    host, _, port = args.portal.rpartition(":")
    print(f"kiosk for PC {args.pc}: open http://127.0.0.1:{args.listen}/  (Ctrl+C to stop)")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(relay(args.listen, host, int(port), args.pc))


if __name__ == "__main__":
    main()
