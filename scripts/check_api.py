"""Smoke test a running local Uvicorn API with standard-library HTTP requests."""
import json
from time import monotonic, sleep
from urllib.request import Request, urlopen

def check():
    base = 'http://127.0.0.1:8000'
    deadline = monotonic() + 75
    while True:
        try:
            with urlopen(base + '/health', timeout=3) as response:
                if json.load(response).get('status') != 'ok':
                    raise RuntimeError("Unexpected health response")
            break
        except OSError:
            if monotonic() >= deadline:
                raise
            sleep(1)
    with urlopen(base + '/console', timeout=5) as response:
        if response.headers.get_content_type() != 'text/html':
            raise RuntimeError("Console did not return HTML")
    payload = dict(task_type='retrieval', risk_level='low', sensitivity='low',
                   active_strategy='direct_small')
    request = Request(base + '/shadow-route', data=json.dumps(payload).encode(),
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=5) as response:
        result = json.load(response)
        if result.get('mode') != 'shadow' or not result.get('recommended_strategy'):
            raise RuntimeError("No shadow recommendation")
    print('Health, console and shadow route passed')

if __name__ == '__main__':
    check()
