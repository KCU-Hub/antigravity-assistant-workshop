"""읽기 전용 Gmail 변경분을 학습 비서에 전달합니다."""

import base64
import re
from email.utils import parseaddr
from html.parser import HTMLParser
from pathlib import Path

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
API = "https://gmail.googleapis.com/gmail/v1/users/me"


def authorize(client: Path, token: Path) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(client), [SCOPE])
    credentials = flow.run_local_server(port=0, prompt="consent")
    with token.open("x", encoding="utf-8", opener=private_file) as stream:
        stream.write(credentials.to_json())


def private_file(path: str, flags: int) -> int:
    import os

    return os.open(path, flags, 0o600)


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag in {"p", "br", "div", "li"}:
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def message_body(part: dict) -> str:
    if part.get("filename"):
        return ""
    children = part.get("parts", [])
    if children:
        if part.get("mimeType") == "multipart/alternative":
            children = sorted(children, key=lambda child: child.get("mimeType") != "text/plain")
            for child in children:
                if body := message_body(child):
                    return body
            return ""
        return "\n".join(filter(None, map(message_body, children)))
    data = part.get("body", {}).get("data", "")
    kind = part.get("mimeType")
    if not data or kind not in {"text/plain", "text/html"}:
        return ""
    decoded = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")
    if kind == "text/plain":
        return decoded
    parser = HTMLText()
    parser.feed(decoded)
    return "".join(parser.text)


class Gmail:
    def __init__(self, token: Path, senders: list[str]):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        self.session = AuthorizedSession(Credentials.from_authorized_user_file(str(token), [SCOPE]))
        self.senders = {sender.casefold() for sender in senders}

    def get(self, path: str, **params):
        response = self.session.get(API + path, params=params, timeout=20)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def pages(self, path: str, **params):
        while True:
            page = self.get(path, **params)
            yield page
            if page is None or not (page_token := page.get("nextPageToken")):
                break
            params["pageToken"] = page_token

    def profile(self) -> tuple[str, str]:
        profile = self.get("/profile")
        if profile is None:
            raise RuntimeError("Gmail 계정 정보를 확인할 수 없습니다.")
        return profile["emailAddress"], profile["historyId"]

    def changes(self, cursor: str, checkpoint: int) -> tuple[str, list[str]]:
        ids = {}
        latest = cursor
        for page in self.pages("/history", startHistoryId=cursor, historyTypes="messageAdded", labelId="INBOX"):
            if page is None:
                # 재동기화를 시작한 뒤 도착한 메일은 다음 변경분 조회에서도 확인합니다.
                _, latest = self.profile()
                for batch in self.pages("/messages", labelIds="INBOX", q=f"after:{max(0, checkpoint - 90)}"):
                    if batch is None:
                        raise RuntimeError("Gmail 받은편지함을 다시 읽지 못했습니다.")
                    ids.update(dict.fromkeys(message["id"] for message in batch.get("messages", [])))
                break
            latest = page["historyId"]
            for entry in page.get("history", []):
                ids.update(dict.fromkeys(item["message"]["id"] for item in entry.get("messagesAdded", [])))
        return latest, list(ids)

    def message(self, message_id: str, started_at: int) -> dict | None:
        message = self.get(f"/messages/{message_id}", format="full")
        if message is None or int(message["internalDate"]) < started_at * 1000:
            return None
        payload = message["payload"]
        headers = {item["name"].lower(): item["value"] for item in payload.get("headers", [])}
        sender = headers.get("from", "")
        if parseaddr(sender)[1].casefold() not in self.senders:
            return None
        body = message_body(payload).strip() or message.get("snippet", "")
        return {
            "kind": "mail_received",
            "sender": sender[:500],
            "subject": headers.get("subject", "(제목 없음)")[:500],
            "body": body[:12000],
            "body_truncated": len(body) > 12000,
            "received_ms": int(message["internalDate"]),
            "url": f"https://mail.google.com/mail/u/0/#inbox/{message_id}",
        }


def validate_sender(address: str) -> str:
    if not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", address):
        raise ValueError("교수 또는 시연 발신자의 이메일 주소를 입력하세요.")
    return address
