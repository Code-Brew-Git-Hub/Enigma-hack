"""Build and serve the team WebView and API against the live educational stand."""
import argparse
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys

from run_mobile_demo import local_address

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=local_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8026)
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535.")
    if bool(args.cert) != bool(args.key):
        parser.error("Provide both --cert and --key.")
    if not ipaddress.ip_address(args.host).is_loopback and not args.cert:
        parser.error("A LAN stand entry requires --cert and --key trusted by the phone.")
    for path in (args.cert, args.key):
        if path and not path.is_file():
            parser.error("TLS file is missing.")
    if not args.skip_build:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            parser.error("Install Node.js and run npm ci in web/.")
        subprocess.run([npm, "run", "build"], cwd=ROOT / "web", check=True)
    web_root = ROOT / "web" / "dist"
    if not (web_root / "index.html").is_file():
        parser.error("Build web/dist first.")
    os.environ.update(BILLING_MODE="stand", ENIGMA_STAND_LOGIN="1", ENIGMA_WEB_ROOT=str(web_root))
    sys.path.insert(0, str(ROOT / "backend"))
    import uvicorn
    protocol = "https" if args.cert else "http"
    print(f"Educational stand WebView: {protocol}://{args.host}:{args.port}/", flush=True)
    uvicorn.run("app.container:app", host=args.host, port=args.port, access_log=False,
                ssl_certfile=str(args.cert) if args.cert else None, ssl_keyfile=str(args.key) if args.key else None)


if __name__ == "__main__":
    main()
