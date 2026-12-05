"""Build and serve the existing WebView with its API for local mobile review."""
import argparse
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def local_address(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as error:
        raise argparse.ArgumentTypeError('Use an IPv4 address of this computer.') from error
    if not (address.is_loopback or address.is_private) or address.is_unspecified or address.is_multicast or address.is_link_local:
        raise argparse.ArgumentTypeError('Use a loopback or private LAN address of this computer.')
    return str(address)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=local_address, default='127.0.0.1',
                        help='Explicit private IPv4 address for a phone on the same LAN; default: loopback.')
    parser.add_argument('--port', type=int, default=8025)
    parser.add_argument('--skip-build', action='store_true', help='Reuse an already built web/dist.')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('Port must be between 1024 and 65535.')
    if not args.skip_build:
        npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
        if npm is None:
            parser.error('npm is missing; install Node.js and run npm ci in web/.')
        subprocess.run([npm, 'run', 'build'], cwd=ROOT / 'web', check=True)
    web_root = ROOT / 'web' / 'dist'
    if not (web_root / 'index.html').is_file():
        parser.error('web/dist/index.html is missing; build the client first.')
    # This candidate deliberately uses synthetic sessions and never reads the stand.
    os.environ.update(BILLING_MODE='simulator', MODEL_PROVIDER='mock', ENIGMA_WEB_ROOT=str(web_root))
    sys.path.insert(0, str(ROOT / 'backend'))
    import uvicorn

    print('Mobile review candidate: simulator/mock; team approval and phone acceptance remain open.', flush=True)
    print(f'Open http://{args.host}:{args.port}/#token=demo-diag-status-3', flush=True)
    uvicorn.run('app.container:app', host=args.host, port=args.port, access_log=False)


if __name__ == '__main__':
    main()
