"""每日名冊同步的結果檔：同步腳本寫、園所管理頁讀。

存成資料庫旁邊的 JSON 而不是資料表：它只是「上一次跑的結果」，不參與任何業務判斷，
掉了下一次執行就會重建。契約見 docs/specs/websystem-roster-sync-v1.md。
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from database import engine

REPORT_FILE_NAME = "websystem_roster_sync_report.json"
# 每天跑一次；超過一天半沒有新結果代表排程停了
STALE_AFTER = timedelta(hours=36)
# 自動加入名單保留的天數：隔天的執行不能把前一天加了誰蓋掉
JOINED_HISTORY_DAYS = 30


def report_path_for_database(database_path: Path) -> Path:
    return database_path.parent / REPORT_FILE_NAME


def read_report(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    report: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return report


def record_run(
    path: Path,
    *,
    as_of: str | None = None,
    joined: list[str] | None = None,
    pending: list[tuple[str, str]] | None = None,
    error: str | None = None,
    now: datetime | None = None,
) -> None:
    """寫入這一次的結果。失敗時保留上一次的待處理清單，只更新時間與錯誤。"""
    ran_at = now or datetime.now(timezone.utc)
    previous = read_report(path) or {}
    history_start = (ran_at - timedelta(days=JOINED_HISTORY_DAYS)).isoformat()
    report = {
        "ran_at": ran_at.isoformat(),
        "error": error,
        "as_of": previous.get("as_of") if error else as_of,
        "pending": previous.get("pending", []) if error else [
            {"kind": kind, "detail": detail} for kind, detail in pending or []
        ],
        "recent_joined": [
            {"joined_at": ran_at.isoformat(), "detail": detail} for detail in joined or []
        ] + [
            row for row in previous.get("recent_joined", [])
            if row["joined_at"] >= history_start
        ],
    }
    # 先寫暫存檔再換名：管理頁不會讀到寫一半的內容
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary_path, path)


def get_roster_sync_status(now: datetime | None = None) -> dict[str, Any]:
    """園所管理頁用的同步狀態；從未執行過時 `ran_at` 為 None。"""
    database_path = engine.url.database
    report = read_report(report_path_for_database(Path(database_path))) if database_path else None
    if report is None:
        return {
            "ran_at": None,
            "is_stale": False,
            "error": None,
            "as_of": None,
            "pending": [],
            "recent_joined": [],
        }
    ran_at = datetime.fromisoformat(report["ran_at"])
    return {**report, "is_stale": (now or datetime.now(timezone.utc)) - ran_at > STALE_AFTER}
