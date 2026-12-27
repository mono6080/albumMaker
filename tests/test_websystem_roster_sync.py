"""每日名冊同步的寫入端：用真的相本 schema 與最小的行政系統快照走完整支腳本。

比對規則由 test_websystem_drift_report.py 釘住；這裡釘的是「無人看管地自動跑」時
不能錯的事。契約見 docs/specs/websystem-roster-sync-v1.md。
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from database import ClassroomMember, Semester, SessionLocal, Student, engine
from scripts import sync_websystem_roster as sync
from services.roster_sync_report_service import (
    REPORT_FILE_NAME,
    get_roster_sync_status,
    read_report,
    record_run,
)
from tests.helpers import assert_status, login, started_client, unique_name

ALBUM_DB = Path(str(engine.url.database))
STARTS_ON, ENDS_ON = "2026-08-01", "2027-01-31"


@pytest.fixture(autouse=True)
def _clean_report():
    path = ALBUM_DB.parent / REPORT_FILE_NAME
    path.unlink(missing_ok=True)
    yield
    path.unlink(missing_ok=True)


def _upstream_snapshot(path: Path, starts_on: str, campus: str, rooms: dict[str, list[tuple]]):
    """rooms: {班名: [(學號, 姓名, onDate, offDate), ...]}"""
    db = sqlite3.connect(path)
    db.executescript(
        """
        create table school_semester (id integer primary key, name text, startDate text);
        create table school_campus (id integer primary key, name text);
        create table school_grade (id integer primary key, name text);
        create table school_clas (id integer primary key, name text, campus_id integer,
                                  grade_id integer, semester_id integer);
        create table core_person (id integer primary key, name text);
        create table student_student (id integer primary key, studentSerial text, person_id integer);
        create table student_claslog (id integer primary key, clas_id integer, student_id integer,
                                      onDate text, offDate text);
        create table personnel_post (id integer primary key, name text);
        create table personnel_staff (id integer primary key, staffSerial text, person_id integer);
        create table personnel_postlog (id integer primary key, clas_id integer, staff_id integer,
                                        post_id integer, onDate text, offDate text);
        insert into school_grade values (1, '四階');
        """
    )
    db.execute("insert into school_semester values (1, '測試學期', ?)", (starts_on,))
    db.execute("insert into school_campus values (1, ?)", (campus,))
    child_id = 0
    for clas_id, (room, children) in enumerate(rooms.items(), start=1):
        db.execute("insert into school_clas values (?, ?, 1, 1, 1)", (clas_id, room))
        for serial, name, on_date, off_date in children:
            child_id += 1
            db.execute("insert into core_person values (?, ?)", (child_id, name))
            db.execute("insert into student_student values (?, ?, ?)", (child_id, serial, child_id))
            db.execute(
                "insert into student_claslog values (?, ?, ?, ?, ?)",
                (child_id, clas_id, child_id, on_date, off_date),
            )
    db.commit()
    db.close()


def _run(monkeypatch, snapshot: Path, *flags: str, as_of: str) -> None:
    monkeypatch.setattr(
        "sys.argv",
        ["sync", "--upstream", str(snapshot), "--db", str(ALBUM_DB), "--as-of", as_of, *flags],
    )
    sync.main()


DAILY = ("--apply", "--new-children-only", "--write-report")


@pytest.fixture
def school(monkeypatch):
    """一個班、兩位已在名冊的孩子；回傳測試要用的座標。"""
    monkeypatch.setattr(sync, "BLAST_RADIUS_RATIO", 10)
    with started_client() as client:
        login(client)
        campus_name, room_name = unique_name("campus"), unique_name("room")
        campus = client.post("/api/organization/campuses", json={"name": campus_name})
        assert_status(campus, 201)
        classroom = client.post(
            "/api/organization/classrooms",
            json={"campus_id": campus.json()["id"], "department": "infant", "name": room_name},
        )
        assert_status(classroom, 201)
        added = client.post(
            f"/api/organization/classrooms/{classroom.json()['id']}/members/batch",
            json={"members": [
                {"name": "留班生", "student_serial": "DN9000001"},
                {"name": "離園生", "student_serial": "DN9000002"},
            ]},
        )
        assert_status(added, 201)
        # 全新資料庫的學期沒有起訖日；正式資料一定有，比對要靠它對上行政系統的學期
        with SessionLocal() as db:
            semester = db.query(Semester).filter(
                Semester.status.in_(("imported", "active"))
            ).one()
            semester.starts_on = date.fromisoformat(STARTS_ON)
            semester.ends_on = date.fromisoformat(ENDS_ON)
            db.commit()
        yield {
            "client": client,
            "classroom_id": classroom.json()["id"],
            "campus": campus_name,
            "room": room_name,
        }


def _active_members(classroom_id: int) -> dict[str, str | None]:
    with SessionLocal() as db:
        rows = (
            db.query(Student.name, Student.album_name)
            .join(ClassroomMember, ClassroomMember.roster_child_id == Student.id)
            .filter(
                ClassroomMember.classroom_id == classroom_id,
                ClassroomMember.ended_at.is_(None),
            )
            .all()
        )
    return {str(name): album_name for name, album_name in rows}


def test_daily_run_adds_new_children_and_only_lists_the_rest(school, monkeypatch, tmp_path):
    """新生自動入班並帶相本稱呼；離園只列出來，不自動把人移掉。再跑一次不會重複建檔。"""
    snapshot = tmp_path / "upstream.db"
    _upstream_snapshot(snapshot, STARTS_ON, school["campus"], {
        school["room"]: [
            ("DN9000001", "留班生", STARTS_ON, ENDS_ON),
            ("DN9000003", "洪小澤.", STARTS_ON, ENDS_ON),
            ("DN9000004", "歐陽小明", STARTS_ON, ENDS_ON),
        ],
    })

    _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    assert _active_members(school["classroom_id"]) == {
        "留班生": "班生",
        "離園生": "園生",
        "洪小澤": "小澤",
        "歐陽小明": None,
    }
    status = school["client"].get("/api/organization/roster-sync").json()
    assert status["error"] is None and status["is_stale"] is False
    joined = [row["detail"] for row in status["recent_joined"]]
    assert len(joined) == 2
    assert "洪小澤（DN9000003）" in joined[0] and "手動設定" not in joined[0]
    assert "歐陽小明" in joined[1] and "手動設定" in joined[1]
    assert any(
        row["kind"] == "名冊：應離園" and "離園生" in row["detail"] for row in status["pending"]
    )

    _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    assert len(_active_members(school["classroom_id"])) == 4
    # 隔天沒有新生，也不能把前一天加了誰蓋掉
    assert len(get_roster_sync_status()["recent_joined"]) == 2


def test_children_added_by_sync_do_not_break_semester_export(school, monkeypatch, tmp_path):
    """同步寫入的時間要跟 API 寫入的一樣是 naive UTC。

    曾經寫成帶 `+00:00` 的字串，讀回來是 timezone-aware；學期匯出依入班時間排序時
    跟其他孩子一比就 TypeError，整個匯出頁打不開（2026-08 到 12 月的正式站）。
    """
    snapshot = tmp_path / "upstream.db"
    _upstream_snapshot(snapshot, STARTS_ON, school["campus"], {
        school["room"]: [
            ("DN9000001", "留班生", STARTS_ON, ENDS_ON),
            ("DN9000003", "新來生", STARTS_ON, ENDS_ON),
        ],
    })

    _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    with SessionLocal() as db:
        members = db.query(ClassroomMember).filter(
            ClassroomMember.classroom_id == school["classroom_id"]
        ).all()
        assert len(members) == 3
        assert all(member.started_at.tzinfo is None for member in members)
        assert all(member.roster_child.created_at.tzinfo is None for member in members)

    client = school["client"]
    semesters = client.get("/api/roster/semesters")
    assert_status(semesters, 200)
    term = next(term for term in semesters.json()["terms"] if term["periods"])
    preview = client.get(
        "/api/roster/semester-export",
        params={
            "semester_id": term["id"],
            "period_ids": [period["template_period_id"] for period in term["periods"]],
        },
    )
    assert_status(preview, 200)
    assert "新來生" in preview.text


def test_child_without_serial_is_never_created_twice(school, monkeypatch, tmp_path):
    """同班同名但相本這位沒學號：比對端列待審，寫入端也不准建檔。

    寫入端原本自己重新判斷「學號不在名冊就建」，只要同一批還有別的新生，這位就會被
    建成第二筆。
    """
    added = school["client"].post(
        f"/api/organization/classrooms/{school['classroom_id']}/members/batch",
        json={"members": [{"name": "無學號"}]},
    )
    assert_status(added, 201)
    snapshot = tmp_path / "upstream.db"
    _upstream_snapshot(snapshot, STARTS_ON, school["campus"], {
        school["room"]: [
            ("DN9000005", "無學號", STARTS_ON, ENDS_ON),
            ("DN9000006", "真新生", STARTS_ON, ENDS_ON),
        ],
    })

    _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    with SessionLocal() as db:
        assert db.query(Student).filter(Student.name == "無學號").count() == 1
        assert db.query(Student).filter(Student.student_serial == "DN9000005").count() == 0
        assert db.query(Student).filter(Student.student_serial == "DN9000006").count() == 1


def test_child_in_a_class_the_album_system_lacks_is_listed(school, monkeypatch, tmp_path):
    snapshot = tmp_path / "upstream.db"
    _upstream_snapshot(snapshot, STARTS_ON, school["campus"], {
        school["room"]: [("DN9000001", "留班生", STARTS_ON, ENDS_ON)],
        "沒有的班": [("DN9000007", "新班生", STARTS_ON, ENDS_ON)],
    })

    _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    status = get_roster_sync_status()
    assert status["recent_joined"] == []
    assert any("新班生" in row["detail"] for row in status["pending"])


def test_blast_radius_abort_is_recorded_and_writes_nothing(school, monkeypatch, tmp_path):
    """沒有人看著的時候，中止也要看得見——否則管理頁只會停在昨天那份正常的結果。"""
    monkeypatch.setattr(sync, "BLAST_RADIUS_RATIO", 0.05)
    snapshot = tmp_path / "upstream.db"
    _upstream_snapshot(snapshot, STARTS_ON, school["campus"], {
        school["room"]: [(f"DN91{i:05d}", f"新生{i}", STARTS_ON, ENDS_ON) for i in range(60)],
    })

    with pytest.raises(SystemExit):
        _run(monkeypatch, snapshot, *DAILY, as_of=STARTS_ON)

    assert len(_active_members(school["classroom_id"])) == 2
    assert "整批中止" in get_roster_sync_status()["error"]


def test_failed_run_keeps_last_known_lists_and_old_history_expires(tmp_path):
    path = tmp_path / REPORT_FILE_NAME
    first = datetime(2026, 12, 1, tzinfo=timezone.utc)
    record_run(path, as_of="2026-12-01", joined=["甲"], pending=[("名冊：應離園", "乙")], now=first)
    record_run(path, error="快照壞了", now=first + timedelta(days=1))

    report = read_report(path)
    assert report is not None
    assert report["error"] == "快照壞了"
    assert report["as_of"] == "2026-12-01"
    assert report["pending"] == [{"kind": "名冊：應離園", "detail": "乙"}]
    assert [row["detail"] for row in report["recent_joined"]] == ["甲"]

    record_run(path, as_of="2027-01-15", now=first + timedelta(days=45))
    report = read_report(path)
    assert report is not None
    assert report["error"] is None and report["pending"] == [] and report["recent_joined"] == []


def test_sync_status_is_admin_only_and_flags_a_stopped_schedule(school):
    client = school["client"]
    never_run = client.get("/api/organization/roster-sync")
    assert_status(never_run, 200)
    assert never_run.json()["ran_at"] is None

    record_run(
        ALBUM_DB.parent / REPORT_FILE_NAME,
        as_of="2026-12-01",
        now=datetime.now(timezone.utc) - timedelta(days=2),
    )
    assert client.get("/api/organization/roster-sync").json()["is_stale"] is True

    client.post("/api/auth/logout")
    client.cookies.clear()
    assert_status(client.get("/api/organization/roster-sync"), 401)
