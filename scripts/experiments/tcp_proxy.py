"""Reenvío TCP mínimo (asyncio). En la prueba 6 local se coloca entre las réplicas y SQL Server;
detener este contenedor reproduce el bloqueo del firewall de Azure SQL (la conexión no llega)."""

import asyncio
import os

TARGET_HOST = os.environ.get("TARGET_HOST", "host.docker.internal")
TARGET_PORT = int(os.environ.get("TARGET_PORT", "1440"))


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


async def handle(cr, cw):
    try:
        sr, sw = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
    except OSError:
        cw.close()
        return
    await asyncio.gather(pipe(cr, sw), pipe(sr, cw))


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 1433)
    async with server:
        await server.serve_forever()


asyncio.run(main())
