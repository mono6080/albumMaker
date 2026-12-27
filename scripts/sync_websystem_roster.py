"""依行政系統把名冊與編班同步過來。**預設 dry-run，`--apply` 才寫入。**

分類與四道安全閘的理由見 `docs/specs/websystem-roster-sync-v1.md`。這支只做「上游說了算」
的那一類；會改變權限或撞上已知死結的，一律只列出來給人處理，不自己決定。

自動套用：
  - 新生建檔並編入班級（名冊沒有這個學號）
  - 已在名冊但沒有在班區間 → 補上
  - 姓名更正
  - 離園（**但該生若有製作中相本則不動**，改列待審）

只列出、不套用：
  - 期中換班（相本歸屬要在匯出時裁決，見 academic-term-reporting-v1）
  - 老師編制異動（`classroom_teachers` 同時決定四處權限行為）
  - 班級增減

用法：

    python scripts/sync_websystem_roster.py --upstream <快照.db> --db backend/album_maker.db
    python scripts/sync_websystem_roster.py --upstream ... --db ... --apply

每日排程（`scripts/run_daily_roster_sync.sh`）另外帶兩個旗標：

  - `--new-children-only`：只自動做新生建檔與入班，姓名更正與離園改為只列出
  - `--write-report`：把結果寫到資料庫旁邊，讓園所管理頁看得到
"""
import argparse
import datetime as dt
import pathlib
import sqlite3
import sys
from contextlib import closing

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
# 後端模組在 repo 是 backend/，在 image 裡是 /app
for module_dir in (SCRIPTS_DIR.parent, SCRIPTS_DIR.parent / "backend", SCRIPTS_DIR):
    if str(module_dir) not in sys.path:
        sys.path.insert(0, str(module_dir))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from database import utc_now  # noqa: E402

from report_websystem_drift import (  # noqa: E402
    diff,
    load_album_state,
    load_upstream_state,
    normalize_name,
    open_readonly,
)
from services.organization_service import auto_fill_roster_child_album_name  # noqa: E402
from services.roster_sync_report_service import (  # noqa: E402
    record_run,
    report_path_for_database,
)

# 單次同步最多能動名冊的幾成。超過就整批中止——防的是上游快照損壞或對應鍵大量失效
# 把名冊洗掉，那種錯不會報錯，只會安靜地把資料改成別的樣子。
BLAST_RADIUS_RATIO = 0.05

JOIN_KINDS = ("名冊：新生應建檔並入班", "名冊：應入班")
RENAME_KIND = "名冊：姓名不符"
DEPART_KIND = "名冊：應離園"
AUTO_KINDS = {*JOIN_KINDS, RENAME_KIND, DEPART_KIND}


def blast_radius_error(auto_count: int, roster_size: int) -> str | None:
    """超過上限就回傳中止訊息。分開成函式是為了測得到——這道閘門擋的是
    「上游快照壞掉把名冊洗掉」，那種錯不會報錯，只會安靜地把資料改成別的樣子。"""
    if roster_size <= 0:
        return "在籍名冊是空的，無法判斷變更幅度"
    ratio = auto_count / roster_size
    if ratio <= BLAST_RADIUS_RATIO:
        return None
    return (
        f"！自動套用 {auto_count} 筆佔在籍名冊 {ratio * 100:.1f}%，"
        f"超過 {BLAST_RADIUS_RATIO * 100:.0f}% 上限——整批中止。"
        "先確認上游快照與對應鍵是不是出了問題。"
    )


def apply_changes(
    db: sqlite3.Connection,
    album: dict,
    upstream: dict,
    serials_by_kind: dict[str, list[str]],
    *,
    snapshot_label: str,
) -> list[str]:
    """照 `diff()` 的 `auto_serials` 套用，不在這裡重新判斷誰該動。

    呼叫端負責 commit／rollback。
    """
    # 與 ORM 寫入的格式一致（naive UTC）。帶 `+00:00` 的值讀回來是 timezone-aware，
    # 跟其他列一起比較就會 TypeError（學期匯出排序入班時間時壞過）
    now = utc_now().isoformat(sep=" ", timespec="microseconds")
    log: list[str] = []

    # 姓名更正：以學號定位，改的是名冊項本身
    for serial in serials_by_kind.get(RENAME_KIND, []):
        here = album["members"][serial]
        clean = normalize_name(upstream["members"][serial]["name"])
        db.execute("update students set name = ? where id = ?", (clean, here["student_id"]))
        log.append(f"改名 {serial} 「{here['name']}」→「{clean}」")

    # 入班：名冊沒有的先建檔，再補在班區間
    for serial in (serial for kind in JOIN_KINDS for serial in serials_by_kind.get(kind, [])):
        up_member = upstream["members"][serial]
        classroom = album["classrooms"][(up_member["campus"], up_member["room"])]
        known = album["serials"].get(serial)
        if known is None:
            clean = normalize_name(up_member["name"])
            cursor = db.execute(
                "insert into students (name, student_serial, created_at) values (?, ?, ?)",
                (clean, serial, now),
            )
            roster_child_id = int(cursor.lastrowid)
            log.append(f"新生建檔 {clean}（{serial}）")
        else:
            roster_child_id = int(known["id"])
        db.execute(
            "insert into classroom_members (classroom_id, roster_child_id, started_at)"
            " values (?, ?, ?)",
            (classroom["id"], roster_child_id, now),
        )
        log.append(f"入班 {serial} → {up_member['campus']}／{up_member['room']}")

    for serial in serials_by_kind.get(DEPART_KIND, []):
        here = album["members"][serial]
        db.execute(
            "update classroom_members set ended_at = ?, end_reason = 'departed' where id = ?",
            (now, here["member_id"]),
        )
        log.append(f"離園 {serial}（{here['name']}）")

    log.append(f"依據上游快照：{snapshot_label}")
    return log


def fill_album_names(database_path: pathlib.Path, serials: list[str]) -> set[str]:
    """替剛入班的孩子推導相本稱呼，回傳推不出來、要人工設定的學號。

    沒有稱呼的孩子相本上會印全名。複姓、四字名、同班撞名政策上不自動拆。
    """
    unresolved: set[str] = set()
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    try:
        with Session(engine, autoflush=False) as session:
            for serial in serials:
                child_id = session.connection().exec_driver_sql(
                    "select id from students where student_serial = ?", (serial,)
                ).scalar_one()
                if auto_fill_roster_child_album_name(session, child_id)["unresolved"]:
                    unresolved.add(serial)
    finally:
        engine.dispose()
    return unresolved


def run(args: argparse.Namespace) -> None:
    with closing(open_readonly(args.db)) as album_ro:
        album = load_album_state(album_ro)
    semester = album["semester"]

    as_of = args.as_of or dt.date.today().isoformat()
    if semester["ends_on"] and as_of > semester["ends_on"]:
        as_of = semester["ends_on"]
    if semester["starts_on"] and as_of < semester["starts_on"]:
        as_of = semester["starts_on"]
    with closing(open_readonly(args.upstream)) as upstream_db:
        upstream = load_upstream_state(upstream_db, semester["starts_on"], as_of)
    plan = diff(album, upstream)

    allowed_kinds = set(JOIN_KINDS) if args.new_children_only else AUTO_KINDS
    roster_size = len(album["members"]) or 1
    auto = [row for row in plan["auto"] if row[0] in allowed_kinds]
    review = plan["review"] + [row for row in plan["auto"] if row[0] not in allowed_kinds]

    print(f"學期 {semester['label']}；基準日 {as_of}；上游快照 {args.upstream}")
    print(f"自動套用 {len(auto)} 筆、需人工處理 {len(review)} 筆（在籍 {len(album['members'])} 位）")
    print()
    for title, rows in (("將自動套用", auto), ("需人工處理（本腳本不動）", review)):
        print(f"=== {title} ===")
        if not rows:
            print("  （無）")
        for kind, detail in rows:
            print(f"  [{kind}] {detail}")
        print()

    blocked = blast_radius_error(len(auto), roster_size)
    if blocked:
        sys.exit(blocked)

    if not args.apply:
        print("（dry-run，未寫入。加 --apply 才執行）")
        if args.write_report:
            record_run(report_path_for_database(args.db), as_of=as_of, pending=auto + review)
        return

    serials_by_kind = {
        kind: serials for kind, serials in plan["auto_serials"].items() if kind in allowed_kinds
    }
    joined: list[str] = []
    if auto:
        log = write_changes(args, album, upstream, serials_by_kind)
        print("=== 已套用 ===")
        for line in log:
            print("  " + line)
        joined_serials = [
            serial for kind in JOIN_KINDS for serial in serials_by_kind.get(kind, [])
        ]
        unresolved = fill_album_names(args.db, joined_serials)
        for serial in joined_serials:
            member = upstream["members"][serial]
            joined.append(
                f"{normalize_name(member['name'])}（{serial}）→ {member['campus']}／{member['room']}"
                + ("；相本稱呼推不出來，請手動設定" if serial in unresolved else "")
            )
    else:
        print("沒有要自動套用的項目。")
    if args.write_report:
        record_run(
            report_path_for_database(args.db),
            as_of=as_of,
            joined=joined,
            pending=review,
        )


def write_changes(
    args: argparse.Namespace,
    album: dict,
    upstream: dict,
    serials_by_kind: dict[str, list[str]],
) -> list[str]:
    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        connection.execute("BEGIN IMMEDIATE")
        log = apply_changes(
            connection, album, upstream, serials_by_kind,
            snapshot_label=str(args.upstream),
        )
        # 只寫目前學期：碰到已結束學期代表分類或對應出錯，freeze trigger 也會擋
        stray = connection.execute(
            """
            select count(*) from classroom_members m
              join classrooms cr on cr.id = m.classroom_id
             where cr.semester_id != ? and m.started_at >= ?
            """,
            (album["semester"]["id"], dt.date.today().isoformat()),
        ).fetchone()[0]
        if stray:
            raise RuntimeError(f"寫到了非目前學期的班級（{stray} 筆），已回滾")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return log


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream", type=pathlib.Path, required=True)
    parser.add_argument("--db", type=pathlib.Path, required=True)
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--apply", action="store_true", help="真的寫入；省略則只預覽")
    parser.add_argument("--new-children-only", action="store_true",
                        help="只自動套用新生建檔與入班，其餘一律只列出")
    parser.add_argument("--write-report", action="store_true",
                        help="把結果寫到資料庫旁邊，供園所管理頁顯示")
    args = parser.parse_args()

    try:
        run(args)
    except (Exception, SystemExit) as error:
        # 失敗也要留下紀錄，否則管理頁只會看到昨天那份正常的結果
        if args.write_report:
            record_run(report_path_for_database(args.db), error=str(error))
        raise


if __name__ == "__main__":
    main()
