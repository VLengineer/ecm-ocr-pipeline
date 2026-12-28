"""Тесты расчёта вклада сотрудников по завершённым задачам."""

from __future__ import annotations

from app.domain.models.analytics import CrmTask, User
from app.domain.services.contributions import build_contributions, contribution_status
from tests.doubles import dt


def _task(
    task_id: str,
    *,
    state: str = "closed",
    performers: tuple[str, ...] = ("u1",),
) -> CrmTask:
    """Задача сделки с заданными исполнителями."""
    return CrmTask(
        task_id=task_id,
        name=f"Задача {task_id}",
        template="_clients._leads:_call",
        state=state,
        performer_id=performers[0] if performers else None,
        performer_ids=performers,
        updated_at=dt("2026-12-10T10:00:00+00:00"),
        deal_id="deal-1",
    )


USERS = {
    "u1": User(user_id="u1", name="Иванов Иван"),
    "u2": User(user_id="u2", name="Петров Пётр"),
}


class TestContributions:
    """Доля завершённых задач; сумма процентов = 100."""

    def test_single_performer_gets_100(self):
        result = build_contributions([_task("t1")], USERS)
        assert len(result) == 1
        assert result[0].user_id == "u1"
        assert result[0].tasks_count == 1
        assert result[0].percent == 100.0

    def test_two_performers_share_proportionally(self):
        tasks = [
            _task("t1", performers=("u1",)),
            _task("t2", performers=("u1",)),
            _task("t3", performers=("u2",)),
        ]
        result = build_contributions(tasks, USERS)
        by_id = {item.user_id: item for item in result}
        assert by_id["u1"].tasks_count == 2
        assert by_id["u2"].tasks_count == 1
        assert by_id["u1"].percent == 66.7
        assert by_id["u2"].percent == 33.3

    def test_cancelled_and_open_tasks_ignored(self):
        tasks = [
            _task("t1", performers=("u1",)),
            _task("t2", state="cancel", performers=("u2",)),
            _task("t3", state="in_progress", performers=("u2",)),
        ]
        result = build_contributions(tasks, USERS)
        assert [item.user_id for item in result] == ["u1"]
        assert result[0].percent == 100.0

    def test_multi_performer_task_splits_weight(self):
        tasks = [
            _task("t1", performers=("u1", "u2")),
            _task("t2", performers=("u1",)),
        ]
        result = build_contributions(tasks, USERS)
        by_id = {item.user_id: item for item in result}
        assert by_id["u1"].tasks_count == 2
        assert by_id["u2"].tasks_count == 1
        assert by_id["u1"].percent == 75.0
        assert by_id["u2"].percent == 25.0

    def test_no_closed_tasks_returns_empty(self):
        result = build_contributions(
            [_task("t1", state="in_progress", performers=("u1",))],
            USERS,
        )
        assert result == []
        assert contribution_status(False) == "no_data"
        assert contribution_status(True) == "ok"

    def test_unknown_user_gets_fallback_name(self):
        result = build_contributions([_task("t1", performers=("u9",))], USERS)
        assert result[0].user_id == "u9"
        assert "u9" in result[0].user_name

    def test_duplicate_performers_counted_once(self):
        result = build_contributions([_task("t1", performers=("u1", "u1"))], USERS)
        assert len(result) == 1
        assert result[0].percent == 100.0

    def test_sorted_by_percent_desc(self):
        tasks = [
            _task("t1", performers=("u2",)),
            _task("t2", performers=("u1",)),
            _task("t3", performers=("u1",)),
        ]
        result = build_contributions(tasks, USERS)
        assert [item.user_id for item in result] == ["u1", "u2"]
