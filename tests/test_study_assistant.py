import base64
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from examples.calendar.calendar_assistant import Event
from examples.calendar.web_assistant import save_event
from examples.study_assistant.__main__ import main
from examples.study_assistant.gmail_source import Gmail, message_body
from examples.study_assistant.worker import collect_calendar, collect_mail, deliver, enqueue, open_state, setting


class StudyAssistantTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.state = self.path / "state.sqlite3"

    @unittest.skipUnless(find_spec("mcp"), "mcp 패키지 필요")
    def test_fresh_conversation_accepts_mock_mail_without_calendar(self):
        conversation = str(uuid4())
        config_root = self.path / "config"
        state_root = self.path / "state"
        with (
            patch("examples.study_assistant.__main__.CONFIG_ROOT", config_root),
            patch("examples.study_assistant.__main__.STATE_ROOT", state_root),
        ):
            with patch.object(sys, "argv", ["study-assistant", "install", "--conversation", conversation, "--mcp", "--mock-mail"]):
                self.assertEqual(main(), 0)
            with patch.object(sys, "argv", ["study-assistant", "sample-mail", "--conversation", conversation, "deadline"]):
                self.assertEqual(main(), 0)
        sidecar_id = f"kcu-study-assistant-{conversation}"
        settings = json.loads((config_root / "config.json").read_text())
        self.assertTrue(settings["sidecars"][sidecar_id]["enabled"])
        config = json.loads((config_root / "sidecars" / sidecar_id / "config.json").read_text())
        self.assertEqual(config["calendar"], "")
        self.assertEqual(config["gmail_token"], "")
        self.assertTrue(config["use_mcp"])
        mcp = json.loads((config_root / "mcp_config.json").read_text())
        self.assertEqual(mcp["mcpServers"]["kcu-study-assistant"]["args"][-1], config["state"])
        with closing(open_state(Path(config["state"]))) as db:
            (payload,) = db.execute("SELECT payload FROM events").fetchone()
        mail = json.loads(payload)
        self.assertEqual(mail["kind"], "mail_received")
        self.assertIn("역할 분담표", mail["subject"])

    def test_calendar_window_and_delivery_retry_after_restart(self):
        calendar = self.path / "KCU-calendar.sqlite3"
        today = date(2026, 11, 28)
        save_event(calendar, Event("자료구조 기말고사", date(2026, 12, 5), "19:00", 60))
        save_event(calendar, Event("운영체제 기말고사", date(2026, 12, 6), "18:00", 60))
        save_event(calendar, Event("역할 분담표 제출", date(2026, 12, 4), "18:00", 15))
        with closing(open_state(self.state)) as db:
            collect_calendar(db, calendar, today)
            with patch("examples.study_assistant.worker.send_event", side_effect=subprocess.TimeoutExpired("agentapi", 45)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    deliver(db, "conversation")
        with closing(open_state(self.state)) as db, patch("examples.study_assistant.worker.send_event") as send:
            collect_calendar(db, calendar, today)
            deliver(db, "conversation")
            deliver(db, "conversation")
            events = [json.loads(call.args[1]) for call in send.call_args_list]
            self.assertEqual([event["kind"] for event in events], ["calendar_linked", "exam_upcoming"])
            self.assertEqual(events[1]["days_until"], 7)
            self.assertEqual(db.execute("SELECT DISTINCT payload FROM events").fetchall(), [("",)])

    def test_gmail_cursor_and_events_commit_together(self):
        class Inbox:
            def profile(self):
                return "sample@example.test", "100"

            def changes(self, cursor, checkpoint):
                return "101", ["first", "second"]

            def message(self, message_id, started_at):
                return {"received_ms": 2000 if message_id == "first" else 3000, "kind": "mail_received"}

        inbox = Inbox()
        with closing(open_state(self.state)) as db:
            collect_mail(db, inbox)
            with patch.object(inbox, "message", side_effect=ConnectionError):
                with self.assertRaises(ConnectionError):
                    collect_mail(db, inbox)
            self.assertEqual(setting(db, "gmail:sample@example.test:cursor"), "100")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone(), (0,))
        with closing(open_state(self.state)) as db:
            collect_mail(db, inbox)
            collect_mail(db, inbox)
            self.assertEqual(setting(db, "gmail:sample@example.test:cursor"), "101")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone(), (2,))

    def test_expired_gmail_cursor_replays_since_checkpoint(self):
        gmail = Gmail.__new__(Gmail)
        with patch.object(gmail, "get", side_effect=[
            None,
            {"emailAddress": "sample@example.test", "historyId": "105"},
            {"messages": [{"id": "one"}], "nextPageToken": "next"},
            {"messages": [{"id": "two"}, {"id": "one"}]},
        ]) as get:
            self.assertEqual(gmail.changes("1", 1000), ("105", ["one", "two"]))
            self.assertEqual(get.call_args_list[2].kwargs["q"], "after:910")
            self.assertEqual(get.call_args_list[3].kwargs["pageToken"], "next")

    def test_gmail_history_dispatches_only_configured_senders(self):
        gmail = Gmail.__new__(Gmail)
        gmail.senders = {"professor@example.test"}

        def response(path, **params):
            if path == "/profile":
                return {"emailAddress": "sample@example.test", "historyId": "100"}
            if path == "/history":
                self.assertEqual(params["startHistoryId"], "100")
                self.assertEqual(params["labelId"], "INBOX")
                return {"historyId": "102", "history": [{"messagesAdded": [
                    {"message": {"id": "1"}}, {"message": {"id": "2"}},
                ]}]}
            address = "Professor@Example.test" if path.endswith("/1") else "someone@example.test"
            return {
                "internalDate": "3000",
                "payload": {
                    "headers": [
                        {"name": "From", "value": f"발신자 <{address}>"},
                        {"name": "Subject", "value": "시험 범위 정정"},
                    ],
                    "mimeType": "text/plain",
                    "body": {"data": base64.urlsafe_b64encode("해시는 제외합니다.".encode()).decode()},
                },
            }

        with (
            closing(open_state(self.state)) as db,
            patch.object(gmail, "get", side_effect=response),
            patch("examples.study_assistant.worker.time.time", return_value=2),
            patch("examples.study_assistant.worker.send_event") as send,
        ):
            collect_mail(db, gmail)
            collect_mail(db, gmail)
            deliver(db, "conversation")
            send.assert_called_once()
            event = json.loads(send.call_args.args[1])
            self.assertEqual(event["body"], "해시는 제외합니다.")
            self.assertTrue(event["event_id"].endswith(":1"))
            self.assertEqual(setting(db, "gmail:sample@example.test:cursor"), "102")

    def test_mail_body_prefers_plain_text_and_ignores_attachment(self):
        def part(kind, content, **extra):
            data = base64.urlsafe_b64encode(content.encode()).decode().rstrip("=")
            return {"mimeType": kind, "body": {"data": data}, **extra}

        payload = {"mimeType": "multipart/mixed", "parts": [
            {"mimeType": "multipart/alternative", "parts": [
                part("text/html", "<p>HTML 본문</p>"), part("text/plain", "일반 본문"),
            ]},
            part("text/plain", "첨부 내용", filename="attachment.txt"),
        ]}
        self.assertEqual(message_body(payload), "일반 본문")
        self.assertEqual(message_body(part("text/html", "<p>본문</p><script>무시</script>")).strip(), "본문")

    def test_delivery_uses_existing_conversation_without_shell(self):
        from examples.study_assistant.worker import send_event

        with patch("examples.study_assistant.worker.subprocess.run") as run:
            send_event("target-id", '{"kind":"mail_received","body":"시험 범위 정정"}')
        args = run.call_args.args[0]
        self.assertEqual(args[:4], ["agentapi", "send-message", "--title=학습 비서", "target-id"])
        self.assertIn("시험 범위 정정", args[-1])
        self.assertNotIn("shell", run.call_args.kwargs)


@unittest.skipUnless(find_spec("mcp"), "MCP 통합 검증에는 mcp 패키지가 필요합니다.")
class StudyAssistantMCPTest(unittest.IsolatedAsyncioTestCase):
    async def test_registered_assistant_reads_notice_and_saves_follow_up_once(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.sqlite3"
            with closing(open_state(state)) as db, db:
                enqueue(db, "sample:deadline", {"kind": "mail_received", "body": "팀 역할 분담표 제출"})

            server = StdioServerParameters(
                command=sys.executable, args=["-m", "examples.study_assistant.mcp_server", str(state)],
                cwd=Path(__file__).resolve().parents[1],
            )
            async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
                await client.initialize()
                with closing(open_state(state)) as db, patch("examples.study_assistant.worker.send_prompt") as send:
                    deliver(db, "conversation", use_mcp=True)
                    send.assert_not_called()
                    result = await client.call_tool("accept_responsibility", {"course": "자료구조"})
                    self.assertFalse(result.isError)
                    deliver(db, "conversation", use_mcp=True)
                    deliver(db, "conversation", use_mcp=True)
                    send.assert_called_once()
                    self.assertIn("알림 번호: 1", send.call_args.args[1])
                    self.assertNotIn("팀 역할 분담표 제출", send.call_args.args[1])

                task = {"notice_id": 1, "title": "팀 역할 분담표 제출", "due": "2026-12-04T18:00:00+09:00"}
                self.assertTrue((await client.call_tool("save_follow_up", task)).isError)
                notice = await client.call_tool("read_notice", {"notice_id": 1})
                self.assertFalse(notice.isError, notice.content)
                self.assertEqual(json.loads(notice.content[0].text)["event"]["body"], task["title"])
                for _ in range(2):
                    self.assertFalse((await client.call_tool("save_follow_up", task)).isError)
                status = await client.call_tool("study_status", {})
                self.assertFalse(status.isError, status.content)
                self.assertEqual(json.loads(status.content[0].text), {"course": "자료구조", "follow_ups": [task]})
                result = await client.call_tool("list_tasks")
                self.assertFalse(result.isError, result.content)
                self.assertEqual(
                    [(task["title"], task["status"]) for task in result.structuredContent["result"]],
                    [("수업 일정과 메일 관리", "in_progress"), ("팀 역할 분담표 제출", "pending")],
                )

    async def test_resumes_unrelated_task_after_server_restart(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.sqlite3"
            with closing(open_state(state)) as db, db:
                db.execute("INSERT INTO follow_ups VALUES (7, '기존 제출 요청', '2026-12-04')")
            server = StdioServerParameters(
                command=sys.executable, args=["-m", "examples.study_assistant.mcp_server", str(state)],
                cwd=Path(__file__).resolve().parents[1],
            )
            async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
                await client.initialize()
                result = await client.call_tool("create_task", {
                    "title": "이사 짐 정리",
                    "goal": "주방과 책상 짐의 포장 순서를 정리한다.",
                })
                self.assertFalse(result.isError, result.content)
                task_id = json.loads(result.content[0].text)["id"]
                progress = "주방 짐을 포장했다. 책상 케이블은 다음에 정리한다."
                updated = await client.call_tool("update_task", {
                    "task_id": task_id, "status": "in_progress", "progress": progress,
                })
                self.assertFalse(updated.isError, updated.content)

            async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
                await client.initialize()
                result = await client.call_tool("list_tasks", {"status": "in_progress"})
                self.assertFalse(result.isError, result.content)
                self.assertEqual([task["id"] for task in result.structuredContent["result"]], [task_id])
                saved = await client.call_tool("get_task", {"task_id": task_id})
                self.assertFalse(saved.isError, saved.content)
                self.assertEqual(json.loads(saved.content[0].text)["progress"], progress)
                updated = await client.call_tool("update_task", {
                    "task_id": task_id, "status": "completed",
                    "progress": "주방 짐과 책상 케이블을 모두 정리했다.",
                })
                self.assertFalse(updated.isError, updated.content)
                self.assertEqual(json.loads(updated.content[0].text)["status"], "completed")
                tasks = await client.call_tool("list_tasks")
                self.assertFalse(tasks.isError, tasks.content)
                self.assertEqual(
                    [task["title"] for task in tasks.structuredContent["result"]],
                    ["기존 제출 요청", "이사 짐 정리"],
                )


if __name__ == "__main__":
    unittest.main()
