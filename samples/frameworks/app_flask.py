"""Exercise Flask routing, JSON requests and response serialization in process."""
import argparse
import json
from pathlib import Path

from flask import Flask, jsonify, request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')

    app = Flask(__name__)
    app.testing = True

    @app.route('/invoice/<int:quantity>', methods=['POST'])
    def invoice(quantity):
        return jsonify(total=quantity * request.get_json()['price'])

    with app.test_client() as client:
        response = client.post('/invoice/6', json={'price': 7})
        if response.status_code != 200 or response.get_json() != {'total': 42}:
            raise RuntimeError('Flask invoice request failed: %r' % response.data)
        if client.get('/invoice/6').status_code != 405:
            raise RuntimeError('Flask accepted an unsupported method')

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'flask': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    main()
