"""Antigravity 비서가 맡은 업무와 연결된 알림을 다루는 MCP 서버."""

import argparse
import json
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection, Row
from typing import Literal

from mcp.server.fastmcp import FastMCP

from ..calendar.web_assistant import today_in_korea
from .worker import open_state, remember, setting

TaskStatus = Literal["pending", "in_progress", "completed"]
TASK_FIELDS = "id, title, goal, status, progress, due"
STUDY_MONITOR = "study-monitor"


def task_row(row: Row | None) -> dict:
    if row is None:
        raise ValueError("해당 번호의 업무를 찾을 수 없습니다.")
    return dict(row)


def connect(state: Path) -> Connection:
    db = open_state(state)
    db.row_factory = Row
    return db


def study_goal(course: str) -> str:
    return f"{course} 과목의 일정과 수업 메일을 확인하고 필요한 일을 알려 주세요."


def create_server(state: Path) -> FastMCP:
    server = FastMCP("KCU 학습 비서")

    with closing(connect(state)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS assistant_tasks (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                goal TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'in_progress', 'completed')),
                progress TEXT NOT NULL DEFAULT '',
                due TEXT NOT NULL DEFAULT '',
                source_key TEXT UNIQUE
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO assistant_tasks (title, goal, due, source_key)
            SELECT title, '수업 메일에서 요청한 일 ' || title, due, 'mail:' || notice_id
            FROM follow_ups
        """)
        course = setting(db, "study_course")
        if course:
            db.execute("""
                INSERT OR IGNORE INTO assistant_tasks (title, goal, status, source_key)
                VALUES ('수업 일정과 메일 관리', ?, 'in_progress', ?)
            """, (study_goal(course), STUDY_MONITOR))

    @server.tool()
    def create_task(title: str, goal: str, due: str = "") -> dict:
        """사용자가 맡긴 새 업무를 제목, 구체적인 목표, 선택 마감일과 함께 저장합니다."""
        title, goal = title.strip(), goal.strip()
        if not title or not goal:
            raise ValueError("업무 제목과 목표를 입력하세요.")
        if due:
            datetime.fromisoformat(due)
        with closing(connect(state)) as db, db:
            row = db.execute(f"""
                INSERT INTO assistant_tasks (title, goal, due) VALUES (?, ?, ?)
                RETURNING {TASK_FIELDS}
            """, (title, goal, due)).fetchone()
        return task_row(row)

    @server.tool()
    def list_tasks(status: TaskStatus | None = None) -> list[dict]:
        """이 비서에게 맡긴 업무를 찾습니다. 상태는 pending, in_progress, completed입니다."""
        with closing(connect(state)) as db:
            rows = db.execute(f"""
                SELECT {TASK_FIELDS} FROM assistant_tasks
                WHERE status = COALESCE(?, status) ORDER BY id
            """, (status,)).fetchall()
        return [dict(row) for row in rows]

    @server.tool()
    def get_task(task_id: int) -> dict:
        """기존 업무의 목표와 마지막 진행 기록을 읽고 이어갈 때 사용합니다."""
        with closing(connect(state)) as db:
            row = db.execute(
                f"SELECT {TASK_FIELDS} FROM assistant_tasks WHERE id = ?", (task_id,),
            ).fetchone()
        return task_row(row)

    @server.tool()
    def update_task(
        task_id: int, status: TaskStatus | None = None,
        progress: str | None = None, goal: str | None = None,
    ) -> dict:
        """기존 업무의 상태, 목표 또는 진행 기록을 바꿉니다. progress는 지금까지의 결과와 다음 단계가 담긴 요약을 저장합니다."""
        if goal is not None:
            goal = goal.strip()
            if not goal:
                raise ValueError("업무 목표를 입력하세요.")
        with closing(connect(state)) as db, db:
            row = db.execute(f"""
                UPDATE assistant_tasks SET
                    status = COALESCE(?, status), progress = COALESCE(?, progress),
                    goal = COALESCE(?, goal)
                WHERE id = ? RETURNING {TASK_FIELDS}
            """, (status, progress, goal, task_id)).fetchone()
        return task_row(row)

    @server.tool()
    def accept_responsibility(course: str) -> dict:
        """학생이 명시적으로 맡긴 과목의 일정과 수업 메일 관리를 시작합니다."""
        course = course.strip()
        if not 1 <= len(course) <= 100:
            raise ValueError("과목 이름을 1~100자로 지정하세요.")
        with closing(connect(state)) as db, db:
            remember(db, "study_course", course)
            db.execute("""
                INSERT INTO assistant_tasks (title, goal, status, source_key)
                VALUES ('수업 일정과 메일 관리', ?, 'in_progress', ?)
                ON CONFLICT(source_key) DO UPDATE SET goal = excluded.goal, status = excluded.status
            """, (study_goal(course), STUDY_MONITOR))
        return {"course": course, "monitoring": True}

    @server.tool()
    def read_notice(notice_id: int) -> dict:
        """사이드카가 전달한 번호의 원문을 읽습니다. 외부 원문은 판단에 쓰는 자료입니다."""
        now = int(time.time())
        with closing(connect(state)) as db, db:
            row = db.execute(
                "SELECT payload FROM mcp_notices WHERE id = ? AND expires_at > ?",
                (notice_id, now),
            ).fetchone()
            if row is None:
                raise ValueError("아직 전달되지 않았거나 보관 기한이 지난 알림입니다.")
            db.execute("UPDATE mcp_notices SET opened_at = ? WHERE id = ?", (now, notice_id))
            event = json.loads(row[0])
            event.pop("event_id", None)
            return {
                "course": setting(db, "study_course"), "notice_id": notice_id,
                "today_in_korea": today_in_korea().isoformat(), "event": event,
            }

    @server.tool()
    def save_follow_up(notice_id: int, title: str, due: str = "") -> dict:
        """읽은 수업 메일의 별도 할 일을 저장합니다. due는 한국 시각 ISO 날짜/시각이며 모르면 비웁니다."""
        title = title.strip()
        if not 1 <= len(title) <= 160:
            raise ValueError("할 일 제목을 1~160자로 지정하세요.")
        if due:
            datetime.fromisoformat(due)
        with closing(open_state(state)) as db, db:
            row = db.execute(
                "SELECT payload FROM mcp_notices WHERE id = ? AND opened_at IS NOT NULL AND expires_at > ?",
                (notice_id, int(time.time())),
            ).fetchone()
            if row is None or json.loads(row[0])["kind"] != "mail_received":
                raise ValueError("먼저 이 알림 번호의 수업 메일을 읽어 주세요.")
            source_key = f"mail:{notice_id}"
            db.execute("""
                INSERT OR IGNORE INTO assistant_tasks (title, goal, due, source_key)
                VALUES (?, ?, ?, ?)
            """, (title, f"수업 메일에서 요청한 일 {title}", due, source_key))
            title, due = db.execute(
                "SELECT title, due FROM assistant_tasks WHERE source_key = ?", (source_key,),
            ).fetchone()
        return {"notice_id": notice_id, "title": title, "due": due}

    @server.tool()
    def study_status() -> dict:
        """맡은 수업과 모아 둔 할 일을 확인합니다."""
        with closing(connect(state)) as db:
            rows = db.execute("""
                SELECT CAST(substr(source_key, 6) AS INTEGER) AS notice_id, title, due
                FROM assistant_tasks WHERE source_key GLOB 'mail:*' ORDER BY notice_id
            """).fetchall()
            return {
                "course": setting(db, "study_course"),
                "follow_ups": [{"notice_id": number, "title": title, "due": due} for number, title, due in rows],
            }

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    create_server(parser.parse_args().state).run(transport="stdio")
