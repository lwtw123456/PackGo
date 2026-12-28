"""Send in-process ASGI requests through FastAPI without httpx or a socket."""
import argparse
import asyncio
import json
from pathlib import Path

from fastapi import FastAPI


async def request(app, price):
    scope = {
        'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'GET', 'scheme': 'http', 'path': '/invoice/6', 'root_path': '',
        'query_string': ('price=' + price).encode('ascii'),
        'headers': [(b'host', b'localhost')], 'client': ('127.0.0.1', 50000),
        'server': ('127.0.0.1', 80),
    }
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {'type': 'http.disconnect'}
        sent = True
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message):
        messages.append(message)

    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    if (messages[0]['type'] != 'http.response.start' or
            messages[-1]['type'] != 'http.response.body' or messages[-1].get('more_body')):
        raise RuntimeError('Incomplete ASGI response')
    body = b''.join(message.get('body', b'') for message in messages[1:])
    return messages[0]['status'], json.loads(body)


async def check():
    app = FastAPI()

    @app.get('/invoice/{quantity}')
    async def invoice(quantity: int, price: int):
        return {'total': quantity * price}

    if await request(app, '7') != (200, {'total': 42}):
        raise RuntimeError('FastAPI invoice request failed')
    status, error = await request(app, 'invalid')
    if status != 422 or not error.get('detail'):
        raise RuntimeError('FastAPI did not validate the price')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')
    asyncio.run(check())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'fastapi': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    main()
