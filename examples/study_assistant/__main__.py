"""KCU 학습 비서의 Antigravity 연결을 설정합니다."""

import argparse
import json
import logging
import os
import sqlite3
import sys
from contextlib import closing
from datetime import timedelta
from importlib.util import find_spec
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4

from ..calendar.calendar_assistant import Event, monday
from ..calendar.web_assistant import save_event, today_in_korea
from .gmail_source import authorize, validate_sender
from .worker import enqueue, open_state, run

ROOT = Path(__file__).resolve().parents[2]
CONFIG_ROOT = Path.home() / ".gemini" / "config"
STATE_ROOT = ROOT / ".workshop" / "study-assistant"
SAMPLE_SENDER = "자료구조 담당 교수 <professor@example.test>"
SAMPLE_MAIL = {
    "scope": ("[자료구조] 기말 시험 범위 정정", "기말고사 범위에서 해시 테이블을 제외합니다. BFS와 DFS는 기존대로 포함합니다."),
    "deadline": ("[자료구조] 역할 분담표 제출 요청", "다음 주 금요일 오후 6시까지 팀 프로젝트 역할 분담표를 제출해 주세요."),
    "unrelated": ("[운영체제] 중간고사 범위 정정", "프로세스 스케줄링은 운영체제 중간고사 범위에서 제외합니다."),
}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def folder_for(conversation: UUID) -> Path:
    return CONFIG_ROOT / "sidecars" / f"kcu-study-assistant-{conversation}"


def sample_calendar(path: Path) -> None:
    if path.exists():
        raise ValueError("새 캘린더 파일 경로를 지정하세요.")
    today = today_in_korea()
    day = min(monday(today) + timedelta(days=9), today + timedelta(days=7))
    path.parent.mkdir(parents=True, exist_ok=True)
    save_event(path, Event("자료구조 기말고사", day, "19:00", 60))


def install(args) -> None:
    directory = folder_for(args.conversation)
    calendar = args.calendar.resolve() if args.calendar else None
    if calendar:
        if not calendar.is_file():
            raise ValueError("먼저 개인 캘린더를 만들어 SQLite 파일을 지정하세요.")
        with closing(sqlite3.connect(calendar.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("SELECT id, title, day, start_time, duration FROM events LIMIT 0")
    if args.interval < 5:
        raise ValueError("확인 간격은 5초 이상이어야 합니다.")
    if args.gmail_token:
        if not args.gmail_token.is_file() or not args.sender:
            raise ValueError("Gmail 토큰 파일과 확인할 교수 이메일 주소를 지정하세요.")
    elif args.sender:
        raise ValueError("교수 이메일 주소를 사용할 때는 Gmail 토큰도 지정하세요.")
    enable_sidecar = bool(args.mock_mail or calendar or args.gmail_token)
    if not enable_sidecar and not args.mcp:
        raise ValueError("--mock-mail, --calendar, --gmail-token 또는 --mcp를 지정하세요.")
    config = {
        "conversation": str(args.conversation),
        "calendar": str(calendar) if calendar else "",
        "interval": args.interval,
        "gmail_token": str(args.gmail_token.resolve()) if args.gmail_token else "",
        "senders": [validate_sender(sender) for sender in args.sender],
        "state": str(STATE_ROOT / f"{args.conversation}.sqlite3"),
    }
    if args.mcp:
        if find_spec("mcp") is None:
            raise ValueError("이 Python 환경에 mcp 패키지를 설치하세요.")
        config["use_mcp"] = True
        mcp_path = CONFIG_ROOT / "mcp_config.json"
        contents = mcp_path.read_text(encoding="utf-8") if mcp_path.exists() else ""
        mcp_config = json.loads(contents) if contents.strip() else {}
        mcp_config.setdefault("mcpServers", {})["kcu-study-assistant"] = {
            "command": sys.executable,
            "args": ["-m", "examples.study_assistant.mcp_server", config["state"]],
            "env": {"PYTHONPATH": str(ROOT)},
        }
    if enable_sidecar:
        spec = read_json(Path(__file__).with_name("sidecar.json"))
        spec["command"] = sys.executable
        spec["env"] = {"PYTHONPATH": str(ROOT)}
        global_config = CONFIG_ROOT / "config.json"
        user_config = read_json(global_config) if global_config.exists() else {}
        user_config.setdefault("sidecars", {})[directory.name] = {"enabled": True}
        write_json(directory / "config.json", config)
        write_json(directory / "sidecar.json", spec)
        write_json(global_config, user_config)
    if args.mcp:
        write_json(mcp_path, mcp_config)
    print("비서를 연결했습니다. Antigravity 앱에서 적용 상태를 확인하세요.")
    if enable_sidecar:
        print(directory)


def sample_mail(args) -> None:
    config = read_json(folder_for(args.conversation) / "config.json")
    subject, body = SAMPLE_MAIL[args.kind]
    with closing(open_state(Path(config["state"]))) as db, db:
        enqueue(db, f"sample:{args.message_id or uuid4()}", {
            "kind": "mail_received",
            "sender": SAMPLE_SENDER,
            "subject": subject,
            "body": body,
            "sample": True,
        })
    print("시연 메일을 넣었습니다.")


def disable(conversation: UUID) -> None:
    config_path = CONFIG_ROOT / "config.json"
    config = read_json(config_path)
    sidecar = config.get("sidecars", {}).get(folder_for(conversation).name)
    if sidecar is None:
        raise ValueError("해당 대화의 사이드카가 등록되어 있지 않습니다.")
    sidecar["enabled"] = False
    write_json(config_path, config)
    print("학습 비서의 이벤트 전달을 껐습니다.")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="대화에 업무 MCP 또는 일정·메일 사이드카 연결")
    setup.add_argument("--conversation", type=UUID, required=True)
    setup.add_argument("--mock-mail", action="store_true", help="모의 메일을 읽는 사이드카 설치")
    setup.add_argument("--calendar", type=Path)
    setup.add_argument("--gmail-token", type=Path)
    setup.add_argument("--sender", action="append", default=[])
    setup.add_argument("--interval", type=int, default=15)
    setup.add_argument("--mcp", action="store_true", help="Antigravity 앱에 학습 비서 MCP 연결")
    stop = commands.add_parser("disable", help="대화의 사이드카 비활성화")
    stop.add_argument("--conversation", type=UUID, required=True)
    auth = commands.add_parser("authorize-gmail", help="시연 Gmail을 읽기 전용으로 승인")
    auth.add_argument("--client", type=Path, required=True)
    auth.add_argument("--token", type=Path, required=True)
    calendar = commands.add_parser("sample-calendar", help="시험 일정이 있는 시연 캘린더 생성")
    calendar.add_argument("path", type=Path)
    mail = commands.add_parser("sample-mail", help="지정한 대화의 시연 받은편지함에 메일 추가")
    mail.add_argument("--conversation", type=UUID, required=True)
    mail.add_argument("kind", choices=SAMPLE_MAIL)
    mail.add_argument("--message-id")
    worker = commands.add_parser("run", help="사이드카 실행")
    worker.add_argument("config", type=Path)
    worker.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "install":
            install(args)
        elif args.command == "disable":
            disable(args.conversation)
        elif args.command == "authorize-gmail":
            if args.token.exists():
                raise ValueError("기존 토큰을 보존하려면 새 파일 경로를 지정하세요.")
            args.token.parent.mkdir(parents=True, exist_ok=True)
            authorize(args.client, args.token)
        elif args.command == "sample-calendar":
            sample_calendar(args.path)
        elif args.command == "sample-mail":
            sample_mail(args)
        elif args.command == "run":
            config = read_json(args.config)
            return 0 if run(config, Path(config["state"]), args.once) else 1
    except (OSError, ValueError, sqlite3.Error, ImportError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
