import argparse
import json
import os
import threading
import time
import webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from kiteconnect import KiteConnect


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        request_token = params.get("request_token", [None])[0]

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

        if request_token:
            self.server.request_token = request_token
            body = "✅ Authentication successful! Token captured. Window can be closed."
        else:
            body = "❌ No request token found in callback."

        self.wfile.write(body.encode("utf-8"))
        self.server.callback_received = True

    def log_message(self, format, *args):
        return


def find_shared_root():
    if Path("/home/ubuntu/NiftyScanner").exists():
        return Path("/home/ubuntu/NiftyScanner")
    if Path("D:/NiftyScanner").exists():
        return Path("D:/NiftyScanner")
    return Path(__file__).resolve().parent.parent.parent


def create_kite_client():
    api_key = os.getenv("KITE_API_KEY")
    api_secret = os.getenv("KITE_API_SECRET")
    redirect_url = os.getenv("KITE_REDIRECT_URL", "http://127.0.0.1:8000/")

    if not api_key or not api_secret:
        shared_root = find_shared_root()
        candidate_creds = [
            shared_root / ".credentials.json",
            Path(__file__).resolve().parent.parent / ".credentials.json",
            Path("/home/ubuntu/NiftyScanner/.credentials.json"),
            Path("D:/NiftyScanner/.credentials.json"),
        ]
        for credentials_path in candidate_creds:
            if credentials_path.exists():
                try:
                    with credentials_path.open("r", encoding="utf-8") as fh:
                        zerodha = json.load(fh).get("zerodha", {})
                    api_key = api_key or zerodha.get("api_key")
                    api_secret = api_secret or zerodha.get("api_secret")
                    if api_key and api_secret:
                        break
                except (FileNotFoundError, json.JSONDecodeError, OSError):
                    pass

    if not api_key or not api_secret:
        raise RuntimeError(
            "KITE_API_KEY and KITE_API_SECRET must be set before starting authentication."
        )

    print(f"✓ API Key: {api_key[:6]}...")
    print("✓ API Secret: configured")
    print(f"✓ Redirect URL: {redirect_url}")

    kite = KiteConnect(api_key=api_key)
    return kite, api_secret, redirect_url


def start_callback_server(redirect_url):
    parsed = urlparse(redirect_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8000

    server = ThreadingHTTPServer((host, port), CallbackHandler)
    server.request_token = None
    server.callback_received = False

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def save_access_token(access_token):
    """Save the access token exclusively in the shared NiftyScanner folder."""
    shared_root = find_shared_root()
    token_file = shared_root / ".kite_access_token"
    token_file.write_text(access_token, encoding="utf-8")
    print(f"\n✅ Access token saved exclusively to shared folder: {token_file}")


def main():
    parser = argparse.ArgumentParser(description="Kite Connect authentication helper")
    parser.add_argument("--request-token", help="Request token from the redirect URL")
    args = parser.parse_args()

    print("\n" + "="*60)
    print("Zerodha Kite Authentication Flow")
    print("="*60 + "\n")

    try:
        kite, api_secret, redirect_url = create_kite_client()
    except RuntimeError as exc:
        print(str(exc))
        print("\nNeeded steps:")
        print("1. Create the app in the Zerodha Kite developer portal")
        print("2. Set the redirect URL there to match KITE_REDIRECT_URL")
        print("3. Use the generated API key and API secret")
        return

    if args.request_token:
        print(f"\n🔄 Exchanging request token for access token...")
        session = kite.generate_session(args.request_token, api_secret)
        access_token = session.get("access_token")
        masked = f"{access_token[:4]}...{access_token[-4:]}" if access_token and len(access_token) > 8 else "****"
        print(f"✅ Access token received: {masked}")
        save_access_token(access_token)
        return

    print("📍 Starting local callback server...")
    server, thread = start_callback_server(redirect_url)
    
    login_url = kite.login_url()
    print(f"\n🔐 Opening Zerodha login page...\n")
    print(f"   {login_url}\n")
    
    print("⏳ Steps to complete:")
    print("   1. Enter your Zerodha credentials")
    print("   2. Complete 2FA authentication")
    print("   3. After success, callback will be captured automatically\n")

    webbrowser.open(login_url)

    print("⏳ Waiting for authentication callback...")
    timeout = 120  # 2 minutes
    start_time = time.time()
    
    while not server.callback_received:
        if time.time() - start_time > timeout:
            print(f"\n❌ Timeout! No callback received after {timeout} seconds")
            server.shutdown()
            server.server_close()
            return
        time.sleep(0.2)

    request_token = server.request_token
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)

    if not request_token:
        print("❌ Failed to get request token")
        return

    print(f"\n✅ Request token captured: {request_token[:10]}...\n")
    print("🔄 Exchanging for access token...")
    
    try:
        session = kite.generate_session(request_token, api_secret)
        access_token = session.get("access_token")
        
        if access_token:
            print(f"✅ Access token obtained!\n")
            save_access_token(access_token)
            
            print("="*60)
            print("✅ Authentication completed successfully!")
            print("="*60 + "\n")
        else:
            print("❌ Failed to get access token from session")
    except Exception as e:
        print(f"❌ Error: {e}")


if __name__ == "__main__":
    main()
