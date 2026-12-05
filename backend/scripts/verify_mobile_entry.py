"""Verify the mobile demo launcher over real loopback HTTP, without external services."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]


def verify():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    checks = []
    with tempfile.TemporaryFile(mode='w+b') as log:
        process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('run_mobile_demo.py')),
                                    '--port', str(port)], cwd=ROOT, stdout=log, stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=5) as client:
                deadline = time.monotonic() + 20
                while True:
                    if process.poll() is not None:
                        raise RuntimeError('Demo server exited before becoming ready.')
                    try:
                        page = client.get('/')
                        break
                    except (httpx.ConnectError, httpx.ConnectTimeout):
                        if time.monotonic() >= deadline:
                            raise RuntimeError('Demo server did not start.')
                        time.sleep(0.1)
                assert page.status_code == 200 and '<div id="root"></div>' in page.text
                assets = re.findall(r'(?:src|href)="(/assets/[^"\s]+)"', page.text)
                assert assets and all(client.get(asset).status_code == 200 for asset in assets)
                checks.append({'case': 'webview_and_assets', 'status': 'passed', 'assets': len(assets)})
                for token in [None, 'invalid']:
                    headers = {} if token is None else {'Authorization': 'Bearer ' + token}
                    response = client.post('/api/chat', json={'text': 'Баланс'}, headers=headers)
                    assert response.status_code == 401
                    assert response.headers['content-type'].startswith('application/json')
                    assert response.json()['error']['code'] == 'invalid_session'
                    checks.append({'case': 'missing_session' if token is None else 'invalid_session', 'status': 401})
                for token, text, field, expected in [
                    ('demo-a', 'Сколько денег осталось?', 'amount_kopecks', 0),
                    ('demo-b', 'Сколько денег осталось?', 'amount_kopecks', 30000),
                    ('demo-diag-status-3', 'Не работает интернет', 'top_up_kopecks', 5001),
                ]:
                    response = client.post('/api/chat', json={'text': text}, headers={'Authorization': 'Bearer ' + token})
                    assert response.status_code == 200
                    assert response.headers['content-type'].startswith('application/x-ndjson')
                    events = [json.loads(line) for line in response.text.splitlines()]
                    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))
                    assert len({event['turn_id'] for event in events}) == 1
                    assert events[0]['type'] == 'accepted' and events[-1]['type'] == 'result'
                    result = events[-1]
                    if field == 'top_up_kopecks':
                        assert result['mode'] == 'simulator'
                    value = result['diagnosis'][field] if field == 'top_up_kopecks' else result['cards'][0][field]
                    assert value == expected
                    checks.append({'case': token, 'events': events})
                for path in ['/.env', '/backend/app/main.py']:
                    assert client.get(path).status_code == 404
                checks.append({'case': 'server_files_not_served', 'status': 'passed'})
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        log.seek(0)
        audit = log.read().decode('utf-8', errors='replace')
        assert 'mode=stand' not in audit
        for check in checks:
            if 'events' not in check:
                continue
            turn_id = check['events'][0]['turn_id']
            assert any('event=routing_finished ' in line and f'turn_id={turn_id}' in line
                       and 'routing=mock' in line for line in audit.splitlines())
            names = ['billing_snapshot_read', 'diagnosis_calculated'] if check['case'] == 'demo-diag-status-3' else ['balance_read']
            for name in names:
                assert any(f'event={name} ' in line and f'turn_id={turn_id}' in line for line in audit.splitlines())
            check['correlated_audit_events'] = names
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / 'web' / 'dist').rglob('*')):
        if path.is_file():
            fingerprint.update(path.relative_to(ROOT).as_posix().encode())
            fingerprint.update(path.read_bytes())
    def git(*args):
        return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()
    return {'revision': git('rev-parse', 'HEAD'), 'working_tree_dirty': bool(git('status', '--porcelain')),
            'checked_at': datetime.now(timezone.utc).isoformat(), 'web_dist_sha256': fingerprint.hexdigest(),
            'mode': 'simulator', 'routing': 'mock', 'transport': 'loopback HTTP to Uvicorn subprocess',
            'phone_tested': False, 'external_calls': 0, 'checks': checks}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = verify()
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Passed {len(report['checks'])} mobile-entry HTTP checks; server stopped; report: {args.output}")
