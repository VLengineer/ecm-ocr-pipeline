"""Тесты правил задач CRM: привязка к сделке, окно, просрочка, обрезка."""

from __future__ import annotations

from datetime import timedelta

from app.domain.constants import (
    MAX_TASK_DESCRIPTION_LEN,
    MAX_TASKS_OPEN,
    MAX_TASKS_WINDOW,
)
from app.domain.services.task_rules import (
    is_overdue,
    link_tasks_to_deals,
    select_open_tasks,
    select_window_tasks,
    task_payload,
    task_template_name,
    truncate_description,
)
from tests.doubles import build_task, build_user, dt

WINDOW_START = dt("2026-12-14T00:00:00+03:00")
WINDOW_END = dt("2026-12-21T00:00:00+03:00")
NOW = dt("2026-12-21T12:00:00+03:00")


class TestLinking:
    """Привязка задач к сделкам охвата."""

    def test_only_deals_in_scope(self):
        """Задачи чужих сделок и без привязки отбрасываются."""
        tasks = [
            build_task("t1", deal_id="deal-1"),
            build_task("t2", deal_id="deal-other"),
            build_task("t3", deal_id=None),
        ]
        linked = link_tasks_to_deals(tasks, {"deal-1", "deal-2"})
        assert [task.task_id for task in linked["deal-1"]] == ["t1"]
        assert linked["deal-2"] == []

    def test_duplicate_tasks_deduplicated(self):
        """Повтор задачи (окно + открытые) не дублируется."""
        task = build_task("t1", deal_id="deal-1")
        linked = link_tasks_to_deals([task, task], {"deal-1"})
        assert len(linked["deal-1"]) == 1


class TestWindowAndOverdue:
    """Окно ``__updatedAt >= window_start`` и просрочка."""

    def test_window_filters_by_updated_at(self):
        """Задача старше окна не попадает в window."""
        old = build_task("old", updated_at=WINDOW_START - timedelta(seconds=1))
        fresh = build_task("fresh", updated_at=WINDOW_START)
        selected = select_window_tasks([old, fresh], WINDOW_START, WINDOW_END)
        assert [task.task_id for task in selected] == ["fresh"]

    def test_window_excludes_tasks_after_window_end(self):
        """Задача, обновлённая после конца отчётной недели, в окно не попадает."""
        inside = build_task("inside", updated_at=WINDOW_END - timedelta(seconds=1))
        after_start = build_task("after-start", updated_at=WINDOW_END)
        next_day = build_task("next-day", updated_at=WINDOW_END + timedelta(hours=6))
        selected = select_window_tasks(
            [inside, after_start, next_day],
            WINDOW_START,
            WINDOW_END,
        )
        assert [task.task_id for task in selected] == ["inside"]

    def test_window_keeps_all_states(self):
        """В окне остаются closed, in_progress и cancel."""
        tasks = [
            build_task("c", state="closed", updated_at=WINDOW_START + timedelta(hours=1)),
            build_task("p", state="in_progress", updated_at=WINDOW_START + timedelta(hours=2)),
            build_task("x", state="cancel", updated_at=WINDOW_START + timedelta(hours=3)),
        ]
        selected = select_window_tasks(tasks, WINDOW_START, WINDOW_END)
        assert {task.task_id for task in selected} == {"c", "p", "x"}

    def test_window_limit_15_newest_first(self):
        """В пакете не больше 15 задач окна, новые сверху."""
        tasks = [
            build_task(
                f"t{i:02d}",
                updated_at=WINDOW_START + timedelta(hours=i),
            )
            for i in range(20)
        ]
        selected = select_window_tasks(tasks, WINDOW_START, WINDOW_END)
        assert len(selected) == MAX_TASKS_WINDOW
        assert selected[0].task_id == "t19"

    def test_open_limit_15_overdue_first(self):
        """Открытые: не больше 15, просроченные впереди."""
        tasks = [
            build_task(
                f"t{i:02d}",
                due_date=NOW + timedelta(days=i),
            )
            for i in range(20)
        ] + [build_task("overdue", due_date=NOW - timedelta(days=1))]
        selected = select_open_tasks(tasks, NOW)
        assert len(selected) == MAX_TASKS_OPEN
        assert selected[0].task_id == "overdue"

    def test_overdue_only_in_progress_and_past_due(self):
        """Просрочена = in_progress и due_date < now."""
        past = NOW - timedelta(days=1)
        assert is_overdue(build_task(state="in_progress", due_date=past), NOW) is True
        assert is_overdue(build_task(state="closed", due_date=past), NOW) is False
        assert is_overdue(build_task(state="cancel", due_date=past), NOW) is False
        assert is_overdue(build_task(state="in_progress", due_date=None), NOW) is False
        assert (
            is_overdue(build_task(state="in_progress", due_date=NOW), NOW) is False
        )


class TestTaskPayload:
    """Пакет задачи и обрезка описания."""

    def test_description_truncated_to_600(self):
        """Описание обрезается до 600 символов."""
        long_text = "x" * 1000
        assert len(truncate_description(long_text)) == MAX_TASK_DESCRIPTION_LEN
        assert truncate_description(None) == ""
        assert truncate_description("short") == "short"

    def test_payload_fields(self):
        """Пакет содержит поля контракта и имя исполнителя."""
        task = build_task(
            due_date=NOW - timedelta(days=1),
            description="y" * 700,
        )
        payload = task_payload(task, {"user-1": build_user()}, NOW)
        assert payload["id"] == "task-1"
        assert payload["template"] == "Звонок"
        assert payload["overdue"] is True
        assert payload["performer_name"] == "Иван Иванов"
        assert len(str(payload["description"])) == 600

    def test_template_name_fallback(self):
        """Неизвестный шаблон возвращается как есть."""
        assert task_template_name("_clients._leads:_letter") == "Письмо"
        assert task_template_name("x:y") == "x:y"
        assert task_template_name(None) == ""
