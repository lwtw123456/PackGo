"""Exercise a standalone Django URLconf and test client without a database."""
import argparse
import json
from pathlib import Path

import django
from django.conf import settings
from django.http import JsonResponse
from django.test import Client
from django.urls import path


def invoice(request, quantity):
    return JsonResponse({'total': quantity * int(request.GET['price'])})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')

    settings.configure(SECRET_KEY='local-test-only', ROOT_URLCONF=__name__,
                       ALLOWED_HOSTS=['testserver'], USE_I18N=False, MIDDLEWARE=[])
    django.setup()
    global urlpatterns
    urlpatterns = [path('invoice/<int:quantity>/', invoice)]
    client = Client()
    response = client.get('/invoice/6/', {'price': 7})
    if response.status_code != 200 or response.json() != {'total': 42}:
        raise RuntimeError('Django invoice request failed: %r' % response.content)
    if client.get('/invoice/invalid/').status_code != 404:
        raise RuntimeError('Django accepted an invalid quantity')

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'django': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    main()
