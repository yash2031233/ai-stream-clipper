"""Upload to YouTube with the official Data API v3 (OAuth, your own channel)."""
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",  # to show which channel is connected
]
ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "client_secret.json"
TOKEN = ROOT / "token.json"
CHANNEL = ROOT / "channel.json"  # cached name of the connected channel


def get_youtube():
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
        if not set(SCOPES) <= set(creds.scopes or []):
            creds = None  # old token without the readonly scope: sign in again
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not SECRETS.exists():
                raise FileNotFoundError(
                    "client_secret.json missing - see README step 4.")
            flow = InstalledAppFlow.from_client_secrets_file(str(SECRETS), SCOPES)
            # select_account forces Google's account + brand-channel picker every time
            creds = flow.run_local_server(
                port=0, prompt="select_account consent",
                success_message="Connected! You can close this tab and go back to Clipper Studio.")
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def connected_channel(refresh: bool = False) -> dict | None:
    """{id, title, handle} of the channel uploads go to, or None if not connected."""
    if not TOKEN.exists():
        return None
    if CHANNEL.exists() and not refresh:
        import json
        return json.loads(CHANNEL.read_text(encoding="utf-8"))
    import json
    items = get_youtube().channels().list(part="snippet", mine=True).execute().get("items", [])
    if not items:
        return None
    s = items[0]["snippet"]
    info = {"id": items[0]["id"], "title": s["title"], "handle": s.get("customUrl", "")}
    CHANNEL.write_text(json.dumps(info), encoding="utf-8")
    return info


def disconnect() -> None:
    for p in (TOKEN, CHANNEL):
        p.unlink(missing_ok=True)


def upload(video: Path, title: str, description: str, tags: list[str],
           cfg: dict) -> str:
    yt = get_youtube()
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:30],
            "categoryId": cfg.get("category_id", "20"),
        },
        "status": {
            "privacyStatus": cfg.get("privacy", "public"),
            "selfDeclaredMadeForKids": False,
        },
    }
    req = yt.videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(video), chunksize=-1, resumable=True),
    )
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]
