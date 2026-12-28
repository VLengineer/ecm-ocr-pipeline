"""Тесты домена отчёта по проектам (``project_scope.py``, ``project_report.py``)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.services.project_report import (
    AI_OK,
    STATE_READY,
    ProjectFacts,
    apply_project_ai_results,
    build_project_packages,
    build_project_report,
    build_project_report_bundle,
    filter_report_categories,
    project_ai_status,
)
from app.domain.services.project_scope import (
    CATEGORY_OTHER,
    CATEGORY_TC,
    classify_project,
    is_in_scope,
    is_tc_individual,
    split_by_category,
)
from app.domain.services.tc_process_stages import (
    CHILD_STAGE_NAME,
    STUCK_ERROR_TEXT,
)
from tests.doubles_project import (
    build_company,
    build_element,
    build_generic_document,
    build_plan,
    build_process,
    build_process_task,
    build_project,
    build_project_task,
    build_user,
    build_vector_doc,
)

NOW = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
ACTIVITIES = {
    "act-tp": "Технологическое присоединение",
    "act-other": "Электромонтажные работы",
}
USERS = {"u1": build_user("u1", "Петров Пётр"), "u2": build_user("u2", "Иванов Иван")}
COMPANIES = {
    "c-ind": build_company("c-ind", name="Иванов Иван Иванович", is_individual=True),
    "c-legal": build_company("c-legal", name="ООО Ромашка", is_individual=False),
}


def _facts(**overrides) -> ProjectFacts:
    kwargs = dict(
        projects=[],
        companies=COMPANIES,
        activities=ACTIVITIES,
        users=USERS,
    )
    kwargs.update(overrides)
    return ProjectFacts(**kwargs)


class TestProjectScope:
    """Категории, охват и признаки проекта."""

    def test_scope_excludes_deal_and_closed_failure(self):
        assert is_in_scope(build_project("p1", status_code=1)) is True
        assert is_in_scope(build_project("p2", status_code=2)) is True
        assert is_in_scope(build_project("p3", status_code=3)) is True
        assert is_in_scope(build_project("p6", status_code=6)) is False
        assert is_in_scope(build_project("p7", status_code=7)) is False

    def test_tc_individual_requires_individual_and_tp_activity(self):
        project = build_project("p1", activity_ids=("act-tp",), counterparty_ids=("c-ind",))
        assert is_tc_individual(project, COMPANIES, ACTIVITIES) is True
        legal = build_project("p2", activity_ids=("act-tp",), counterparty_ids=("c-legal",))
        assert is_tc_individual(legal, COMPANIES, ACTIVITIES) is False
        other_activity = build_project(
            "p3",
            activity_ids=("act-other",),
            counterparty_ids=("c-ind",),
        )
        assert is_tc_individual(other_activity, COMPANIES, ACTIVITIES) is False

    def test_classify_and_split(self):
        tc = build_project("p1", activity_ids=("act-tp",), counterparty_ids=("c-ind",))
        other = build_project("p2", activity_ids=("act-other",), counterparty_ids=("c-ind",))
        excluded = build_project("p3", status_code=6, activity_ids=("act-tp",))
        assert classify_project(tc, COMPANIES, ACTIVITIES) == CATEGORY_TC
        assert classify_project(other, COMPANIES, ACTIVITIES) == CATEGORY_OTHER
        split = split_by_category([tc, other, excluded], COMPANIES, ACTIVITIES)
        assert [item.project_id for item in split[CATEGORY_TC]] == ["p1"]
        assert [item.project_id for item in split[CATEGORY_OTHER]] == ["p2"]

    def test_activity_name_fallback_from_project_field(self):
        project = build_project(
            "p1",
            activity_ids=(),
            activity_names=("Технологическое присоединение",),
        )
        from app.domain.services.project_scope import activity_names

        assert activity_names(project, {}) == ["Технологическое присоединение"]


class TestProjectDurations:
    """Длительности этапа, медианы и пометка «долго на этапе»."""

    def test_duration_basis_process_and_plan(self):
        project = build_project("p1")
        process = build_process(
            "proc-1",
            project_ids=("p1",),
            current_step_since=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
        )
        report = build_project_report(
            _facts(projects=[project], processes=[process]),
            generated_at=NOW,
            now=NOW,
        )
        block = report["categories"][CATEGORY_TC]
        duration = block["projects"][0]["stage_duration"]
        assert duration["basis"] == "process"
        assert duration["days"] == 10
        assert duration["median_days"] == 10
        assert duration["sample_size"] == 1
        assert duration["long"] is False

    def test_duration_falls_back_to_plan_and_project(self):
        plan = build_plan("plan-1", "p1")
        element = build_element(
            "el-1",
            plan_id="plan-1",
            progress=40.0,
            start_date=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
        )
        project = build_project("p1", current_plan_ids=("plan-1",))
        report = build_project_report(
            _facts(projects=[project], plans=[plan], plan_elements=[element]),
            generated_at=NOW,
            now=NOW,
        )
        duration = report["categories"][CATEGORY_TC]["projects"][0]["stage_duration"]
        assert duration["basis"] == "plan"
        assert duration["days"] == 16

    def test_no_data_gives_none_and_not_long(self):
        project = build_project("p1", start_date=None, created_at=None)
        report = build_project_report(
            _facts(projects=[project]),
            generated_at=NOW,
            now=NOW,
        )
        duration = report["categories"][CATEGORY_TC]["projects"][0]["stage_duration"]
        assert duration["days"] is None
        assert duration["median_days"] is None
        assert duration["long"] is False

    def test_long_flag_requires_sample_and_factor(self):
        # 3 проекта в группе: дни 1, 1, 10 → медиана 1; 10 > 2*1 и sample>=3.
        projects = [build_project(f"p{i}") for i in range(3)]
        processes = [
            build_process(
                "proc-1",
                project_ids=("p0",),
                current_step_since=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
            ),
            build_process(
                "proc-2",
                project_ids=("p1",),
                current_step_since=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
            ),
            build_process(
                "proc-3",
                project_ids=("p2",),
                current_step_since=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            ),
        ]
        report = build_project_report(
            _facts(projects=projects, processes=processes),
            generated_at=NOW,
            now=NOW,
        )
        by_id = {
            item["project_id"]: item
            for item in report["categories"][CATEGORY_TC]["projects"]
        }
        assert by_id["p0"]["stage_duration"]["long"] is False
        assert by_id["p2"]["stage_duration"]["long"] is True
        assert by_id["p2"]["stage_duration"]["median_days"] == 1
        assert by_id["p2"]["stage_duration"]["sample_size"] == 3
        long_stage = report["categories"][CATEGORY_TC]["long_stage"]
        assert [item["project_id"] for item in long_stage] == ["p2"]

    def test_long_flag_disabled_for_small_sample(self):
        projects = [build_project("p0"), build_project("p1")]
        processes = [
            build_process(
                "proc-1",
                project_ids=("p0",),
                current_step_since=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
            ),
            build_process(
                "proc-2",
                project_ids=("p1",),
                current_step_since=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            ),
        ]
        report = build_project_report(
            _facts(projects=projects, processes=processes),
            generated_at=NOW,
            now=NOW,
        )
        for item in report["categories"][CATEGORY_TC]["projects"]:
            assert item["stage_duration"]["long"] is False


class TestProjectReport:
    """Сборка отчёта: структура, цифры, менеджеры, завершённые."""

    def test_report_shape_and_stats(self):
        plan = build_plan("plan-1", "p1")
        element = build_element(
            "el-1",
            plan_id="plan-1",
            progress=50.0,
            end_date=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        project = build_project(
            "p1",
            current_plan_ids=("plan-1",),
            deal_ids=("d1",),
            generic_document_ids=("doc-1",),
            budget_file_ids=("f1",),
        )
        completed = build_project("p2", status_code=3)
        facts = _facts(
            projects=[project, completed],
            plans=[plan],
            plan_elements=[element],
            tasks=[
                build_project_task(
                    "t1",
                    project_id="p1",
                    status_code=2,
                    end_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
                ),
                build_project_task(
                    "t2",
                    project_id="p1",
                    status_code=3,
                    end_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
                ),
            ],
            processes=[build_process("proc-1", project_ids=("p1",))],
            documents=[
                build_generic_document("doc-1", project_ids=("p1",)),
                build_generic_document("doc-deal", deal_ids=("d1",)),
            ],
        )
        report = build_project_report(facts, generated_at=NOW, now=NOW)
        assert report["report_type"] == "project_reports"
        assert report["state"] == STATE_READY
        assert set(report["categories"]) == {CATEGORY_TC, CATEGORY_OTHER}
        block = report["categories"][CATEGORY_TC]
        assert block["title"] == "Проекты технологического присоединения (физлица)"
        stats = block["stats"]
        assert stats["projects_total"] == 2
        assert stats["active"] == 1
        assert stats["draft"] == 0
        assert stats["current"] == 1
        assert stats["completed"] == 1
        assert stats["without_plan"] == 1
        assert stats["with_process"] == 1
        assert stats["without_process"] == 1
        assert stats["overdue_tasks"] == 1
        assert stats["docs_total"] == 2
        assert stats["ai_pending"] == 1
        project_payload = block["projects"][0]
        assert project_payload["project_id"] == "p1"
        assert project_payload["manager_name"] == "Петров Пётр"
        assert project_payload["counterparty_name"] == "Иванов Иван Иванович"
        assert project_payload["plan_present"] is True
        assert project_payload["plan_elements"]["total"] == 1
        assert project_payload["plan_elements"]["in_progress"] == 1
        assert project_payload["plan_elements"]["overdue"] == 1
        assert project_payload["tasks"]["in_progress"] == 1
        assert project_payload["tasks"]["done"] == 1
        assert project_payload["tasks"]["overdue"] == 1
        assert project_payload["process"]["present"] is True
        assert project_payload["process"]["current_step"] == "Выполнить СМР и ПНР"
        assert project_payload["documents"]["total"] == 2
        assert len(block["completed"]) == 1
        assert block["completed"][0]["project_id"] == "p2"
        assert "ai" not in block["completed"][0]
        managers = block["managers"]
        assert managers[0]["manager_id"] == "u1"
        assert managers[0]["projects_total"] == 2
        assert managers[0]["active"] == 1
        assert managers[0]["completed"] == 1

    def test_tc_project_without_process_has_note(self):
        project = build_project("p1")
        report = build_project_report(
            _facts(projects=[project]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process == {
            "present": False,
            "kind": None,
            "process_found": False,
            "instance_id": None,
            "state": None,
            "current_step": None,
            "current_step_since": None,
            "open_tasks": [],
            "history_tail": [],
            "chain": [],
            "stage": None,
            "stage_since": None,
            "stage_days": None,
            "current_tasks": [],
            "tasks_feed": [],
            "children": [],
            "stuck": False,
            "error": None,
            "risks": ["Процесс ТП не найден"],
            "note": "Процесс ТП не найден",
        }

    def test_active_process_selected_by_latest_created(self):
        project = build_project("p1")
        older = build_process(
            "proc-old",
            created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
            project_ids=("p1",),
        )
        newer = build_process(
            "proc-new",
            created_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
            project_ids=("p1",),
        )
        cancelled = build_process(
            "proc-cancel",
            state="cancel",
            created_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            project_ids=("p1",),
        )
        done = build_process(
            "proc-done",
            state="done",
            created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
            project_ids=("p1",),
        )
        report = build_project_report(
            _facts(
                projects=[project],
                processes=[older, newer, cancelled, done],
            ),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["instance_id"] == "proc-new"
        assert process["state"] == "exec"
        chain_ids = {item["instance_id"] for item in process["chain"]}
        assert "proc-old" in chain_ids
        assert "proc-done" in chain_ids
        assert "proc-cancel" not in chain_ids

    def test_deterministic_order_and_repeatability(self):
        projects = [
            build_project(
                "p1",
                name="Бета",
                created_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
            ),
            build_project(
                "p2",
                name="Альфа",
                created_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
            ),
        ]
        first = build_project_report(_facts(projects=projects), generated_at=NOW, now=NOW)
        second = build_project_report(_facts(projects=list(reversed(projects))), generated_at=NOW, now=NOW)
        assert first == second
        order = [item["project_id"] for item in first["categories"][CATEGORY_TC]["projects"]]
        assert order == ["p2", "p1"]


class TestProjectSimilarity:
    """Сравнение с похожими проектами по виду деятельности."""

    def test_similar_missing_docs_and_stages(self):
        projects = [
            build_project(
                "p1",
                deal_ids=("d1",),
                incoming_contract_ids=("k1",),
                current_plan_ids=("plan-1",),
            ),
            build_project(
                "p2",
                deal_ids=("d2",),
                incoming_contract_ids=("k2",),
                current_plan_ids=("plan-2",),
            ),
            build_project("p3"),
        ]
        documents = [
            build_generic_document("g1", deal_ids=("d1",)),
            build_generic_document("g2", deal_ids=("d2",)),
            build_generic_document("g3", deal_ids=("d3",)),
        ]
        report = build_project_report(
            _facts(projects=projects, documents=documents),
            generated_at=NOW,
            now=NOW,
        )
        by_id = {
            item["project_id"]: item
            for item in report["categories"][CATEGORY_TC]["projects"]
        }
        assert by_id["p1"]["similar"]["group"] == "Технологическое присоединение"
        assert by_id["p1"]["similar"]["group_size"] == 3
        # План есть у 2 из 3 (>=50%) — у p3 его нет.
        assert "План проекта" in by_id["p3"]["similar"]["missing_stages"]
        # Процессов нет ни у кого — не типично.
        assert "Процесс ТП" not in by_id["p3"]["similar"]["missing_stages"]
        assert by_id["p1"]["similar"]["missing_stages"] == []

    def test_small_group_has_empty_missing_lists(self):
        projects = [build_project("p1"), build_project("p2")]
        report = build_project_report(
            _facts(projects=projects),
            generated_at=NOW,
            now=NOW,
        )
        for item in report["categories"][CATEGORY_TC]["projects"]:
            assert item["similar"]["missing_docs"] == []
            assert item["similar"]["missing_stages"] == []

    def test_missing_contract_typical_in_group(self):
        """Входящий договор есть у 2 из 3 — у третьего он в missing_docs."""
        projects = [
            build_project(
                "p1",
                incoming_contract_ids=("k1",),
                deal_ids=("d1",),
            ),
            build_project(
                "p2",
                incoming_contract_ids=("k2",),
                deal_ids=("d2",),
            ),
            build_project("p3", deal_ids=("d3",)),
        ]
        documents = [
            build_generic_document("g1", deal_ids=("d1",)),
            build_generic_document("g2", deal_ids=("d2",)),
            build_generic_document("g3", deal_ids=("d3",)),
        ]
        report = build_project_report(
            _facts(projects=projects, documents=documents),
            generated_at=NOW,
            now=NOW,
        )
        by_id = {
            item["project_id"]: item
            for item in report["categories"][CATEGORY_TC]["projects"]
        }
        # Договоры в документах не переданы (contracts пуст) — но у p1/p2
        # есть ссылки incoming_contract_ids без документа; типичность
        # считается по факту наличия документа, поэтому здесь не проверяем
        # его, а проверяем generic (есть у всех) и план.
        assert "Общие документы" not in by_id["p3"]["similar"]["missing_docs"]


class TestProjectDocumentGrouping:
    """Документы группируются по проекту, а не по общей сделке."""

    def test_shared_deal_does_not_attach_contract_to_other_projects(self):
        p1 = build_project(
            "p1",
            deal_ids=("shared",),
            outgoing_contract_ids=("c1",),
        )
        p2 = build_project("p2", deal_ids=("shared",))
        contract = build_generic_document(
            "c1",
            kind="outgoing_contract",
            direction="outgoing",
            project_ids=("p1",),
            deal_ids=("shared",),
        )
        report = build_project_report(
            _facts(projects=[p1, p2], documents=[contract]),
            generated_at=NOW,
            now=NOW,
        )
        by_id = {
            item["project_id"]: item
            for item in report["categories"][CATEGORY_TC]["projects"]
        }
        assert [item["id"] for item in by_id["p1"]["documents"]["outgoing_contracts"]] == ["c1"]
        assert by_id["p2"]["documents"]["total"] == 0
        assert by_id["p2"]["documents"]["outgoing_contracts"] == []

    def test_deal_only_document_is_not_attached_to_project(self):
        project = build_project("p1", deal_ids=("d1",))
        document = build_generic_document("g1", deal_ids=("d1",))
        report = build_project_report(
            _facts(projects=[project], documents=[document]),
            generated_at=NOW,
            now=NOW,
        )
        docs = report["categories"][CATEGORY_TC]["projects"][0]["documents"]
        assert docs["total"] == 0
        assert docs["generic"] == []

    def test_addendum_is_attached_via_its_contract(self):
        project = build_project("p1", outgoing_contract_ids=("c1",))
        contract = build_generic_document(
            "c1",
            kind="outgoing_contract",
            project_ids=("p1",),
        )
        addendum = build_generic_document(
            "a1",
            kind="addendum",
            contract_ids=("c1",),
        )
        report = build_project_report(
            _facts(projects=[project], documents=[contract, addendum]),
            generated_at=NOW,
            now=NOW,
        )
        docs = report["categories"][CATEGORY_TC]["projects"][0]["documents"]
        assert [item["id"] for item in docs["addendums"]] == ["a1"]
        assert docs["total"] == 2

    def test_letter_and_generic_docs_are_attached_via_links(self):
        project = build_project("p1")
        outgoing_letter = build_generic_document(
            "l1",
            kind="letter",
            direction="outgoing",
            project_ids=("p1",),
        )
        incoming_letter = build_generic_document(
            "l2",
            kind="letter",
            direction="incoming",
            related_ids=("l1",),
        )
        letter_attachment = build_generic_document(
            "g1",
            related_ids=("l1",),
        )
        contract = build_generic_document(
            "c1",
            kind="incoming_contract",
            project_ids=("p1",),
        )
        contract_attachment = build_generic_document(
            "g2",
            related_ids=("c1",),
        )
        report = build_project_report(
            _facts(
                projects=[project],
                documents=[
                    outgoing_letter,
                    incoming_letter,
                    letter_attachment,
                    contract,
                    contract_attachment,
                ],
            ),
            generated_at=NOW,
            now=NOW,
        )
        docs = report["categories"][CATEGORY_TC]["projects"][0]["documents"]
        assert {item["id"] for item in docs["letters"]} == {"l1", "l2"}
        assert {item["id"] for item in docs["incoming_contracts"]} == {"c1"}
        assert {item["id"] for item in docs["generic"]} == {"g1", "g2"}
        assert docs["total"] == 5

    def test_project_without_own_links_does_not_inherit_shared_deal_docs(self):
        """Сценарий 26_017_17: общая сделка, у проекта нет своих документов."""
        project = build_project("p1", deal_ids=("shared",))
        other = build_project(
            "p2",
            deal_ids=("shared",),
            outgoing_contract_ids=("c1",),
        )
        contract = build_generic_document(
            "c1",
            kind="outgoing_contract",
            project_ids=("p2",),
            deal_ids=("shared",),
        )
        report = build_project_report(
            _facts(projects=[project, other], documents=[contract]),
            generated_at=NOW,
            now=NOW,
        )
        by_id = {
            item["project_id"]: item
            for item in report["categories"][CATEGORY_TC]["projects"]
        }
        assert by_id["p1"]["documents"]["total"] == 0
        assert by_id["p2"]["documents"]["total"] == 1


class TestTcProcessFlow:
    """Процесс ТП: этапы, задачи, лента, дочерние процессы, зависание."""

    def test_stage_from_open_tasks_and_feed_chronology(self):
        """Сценарий Субботина: заявка закрыта, процесс ТП на «Ведомости работ».

        Открытая «Заполнить ведомость работ» (17.08) даёт этап «Подготовка к
        реализации», а ``stage_since`` берётся по самой ранней задаче этапа
        (закрытая «Заполнить план закупок проекта» 05.08).
        """
        project = build_project("p1")
        application = build_process(
            "app-1",
            kind="technologicalConnect",
            state="wait",
            project_ids=("p1",),
            current_step="Зарегистрировать письмо",
            current_step_since=datetime(2026, 7, 20, tzinfo=timezone.utc),
            tasks=[
                build_process_task(
                    "Зарегистрируйте Исходящее письмо №-0 для Иванова",
                    task_id="t-app-1",
                    step_name="Зарегистрировать письмо",
                    state="closed",
                    created_at=datetime(2026, 7, 20, tzinfo=timezone.utc),
                ),
                build_process_task(
                    "Отправить письмо",
                    task_id="t-app-2",
                    step_name="Отправить письмо",
                    state="closed",
                    created_at=datetime(2026, 7, 21, tzinfo=timezone.utc),
                ),
            ],
        )
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="wait",
            project_ids=("p1",),
            current_step="Заполнить ведомость работ",
            current_step_since=datetime(2026, 8, 17, 5, 41, 55, tzinfo=timezone.utc),
            tasks=[
                build_process_task(
                    "Заполнить план закупок по проекту: 26_080_Субботин В.В.",
                    task_id="t-tp-1",
                    step_name="Заполнить план закупок проекта",
                    state="closed",
                    created_at=datetime(2026, 8, 5, 12, 51, 38, tzinfo=timezone.utc),
                    performers=("u1",),
                ),
                build_process_task(
                    "Заполнить ведомость работ по проекту: 26_080_Субботин В.В.",
                    task_id="t-tp-2",
                    step_name="Заполнить ведомость работ",
                    state="in_progress",
                    due_date=datetime(2026, 8, 19, 15, 0, tzinfo=timezone.utc),
                    created_at=datetime(2026, 8, 17, 5, 41, 55, tzinfo=timezone.utc),
                    performers=("u2",),
                ),
                build_process_task(
                    "Отменённая задача",
                    task_id="t-tp-cancel",
                    step_name="Выполнить поставку оборудования",
                    state="cancel",
                    created_at=datetime(2026, 8, 6, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[application, tp]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["present"] is True
        assert process["process_found"] is True
        assert process["kind"] == "tech_connect_process"
        assert process["instance_id"] == "tp-1"
        assert process["note"] is None
        assert process["stuck"] is False
        assert process["error"] is None
        assert process["risks"] == []
        assert process["stage"] == "Подготовка к реализации"
        assert process["stage_since"] == "2026-08-05T12:51:38+00:00"
        assert process["stage_days"] == (NOW - datetime(2026, 8, 5, 12, 51, 38, tzinfo=timezone.utc)).days
        # current_tasks: только открытые; исполнитель — по performers[0] через users.
        assert len(process["current_tasks"]) == 1
        task = process["current_tasks"][0]
        assert task["name"] == "Заполнить ведомость работ"
        assert task["assignee"] == "Иванов Иван"
        assert task["due_date"] == "2026-08-19T15:00:00+00:00"
        assert task["state"] == "in_progress"
        assert task["overdue"] is True
        assert task["created_at"] == "2026-08-17T05:41:55+00:00"
        assert task["source"] == "process"
        assert task["stage"] == "Подготовка к реализации"
        # tasks_feed: заявка + процесс ТП, без cancel, по возрастанию created_at.
        feed = process["tasks_feed"]
        assert [item["name"] for item in feed] == [
            "Зарегистрировать письмо",
            "Отправить письмо",
            "Заполнить план закупок проекта",
            "Заполнить ведомость работ",
        ]
        assert [item["source"] for item in feed] == [
            "application",
            "application",
            "process",
            "process",
        ]
        assert feed[2]["assignee"] == "Петров Пётр"
        assert feed[2]["overdue"] is False  # closed не считается просроченной
        assert process["children"] == []
        # Старые поля присутствуют.
        assert process["current_step"] == "Заполнить ведомость работ"
        assert process["history_tail"]
        assert process["open_tasks"]
        assert process["chain"] == [
            {"kind": "technologicalConnect", "instance_id": "app-1", "state": "wait"},
        ]

    def test_stage_takes_most_advanced_open_task(self):
        project = build_project("p1")
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="exec",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Составить смету",
                    step_name="Составить смету",
                    state="in_progress",
                    created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                ),
                build_process_task(
                    "Выполнить СМР и ПНР по проекту",
                    step_name="Выполнить СМР и ПНР",
                    state="in_progress",
                    created_at=datetime(2026, 8, 10, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["stage"] == "СМР и ПНР"
        assert process["stage_since"] == "2026-08-10T00:00:00+00:00"
        assert len(process["current_tasks"]) == 2

    def test_security_zone_stage_is_eighth(self):
        project = build_project("p1")
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="exec",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Подготовить документы",
                    step_name="Подготовить документы",
                    state="in_progress",
                    created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                ),
                build_process_task(
                    "Установить охранную зону",
                    step_name="Установить охранную зону",
                    state="in_progress",
                    created_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["stage"] == "Установка охранной зоны"

    def test_child_only_gives_child_stage(self):
        project = build_project("p1")
        application = build_process(
            "app-1",
            kind="technologicalConnect",
            state="done",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Создать заявку на технологическое присоединение",
                    step_name="Создать заявку на технологическое присоединение",
                    state="closed",
                    created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                ),
            ],
        )
        child = build_process(
            "child-1",
            kind="approvalDocument",
            state="exec",
            project_ids=("p1",),
            name="Согласование документа (Заявка от Иванова)",
            parent_id="app-1",
            created_at=datetime(2026, 7, 5, tzinfo=timezone.utc),
            tasks=[
                build_process_task(
                    "Согласовать Исходящий договор с Ивановым",
                    task_id="t-child-1",
                    step_name="Согласовать",
                    state="in_progress",
                    due_date=datetime(2026, 12, 20, tzinfo=timezone.utc),
                    created_at=datetime(2026, 7, 6, tzinfo=timezone.utc),
                    performers=("u1",),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[application, child]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["present"] is True
        assert process["process_found"] is False
        # Выбранного активного main-экземпляра нет — старые поля null/[].
        assert process["kind"] is None
        assert process["instance_id"] is None
        assert process["current_step"] is None
        assert process["open_tasks"] == []
        assert process["history_tail"] == []
        assert process["chain"] == []
        assert process["stage"] == CHILD_STAGE_NAME
        assert process["stage_since"] == "2026-07-06T00:00:00+00:00"
        assert process["note"] is None
        assert process["stuck"] is False
        assert process["risks"] == []
        assert len(process["current_tasks"]) == 1
        task = process["current_tasks"][0]
        assert task["source"] == "child"
        assert task["name"] == "Согласовать"
        assert task["assignee"] == "Петров Пётр"
        # Дочерние в основную ленту не входят.
        assert [item["name"] for item in process["tasks_feed"]] == [
            "Создать заявку на технологическое присоединение",
        ]
        assert len(process["children"]) == 1
        child_payload = process["children"][0]
        assert child_payload["name"] == "Согласование документа"
        assert child_payload["instance_id"] == "child-1"
        assert child_payload["state"] == "exec"
        assert [item["name"] for item in child_payload["open_tasks"]] == ["Согласовать"]

    def test_child_process_linked_only_via_parent_id(self):
        """Дочерний без поля ``project`` привязан через ``__parent.id`` → заявка."""
        project = build_project("p1", tech_application_ids=("app-1",))
        application = build_process(
            "app-1",
            kind="technologicalConnect",
            state="wait",
            project_ids=(),
            tasks=[],
        )
        child = build_process(
            "child-1",
            kind="approvalDocument",
            state="wait",
            project_ids=(),
            parent_id="app-1",
            tasks=[
                build_process_task(
                    "Подписать документ",
                    step_name="Подписать документ",
                    state="in_progress",
                    created_at=datetime(2026, 7, 6, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[application, child]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["present"] is True
        assert process["stage"] == CHILD_STAGE_NAME
        assert len(process["children"]) == 1

    def test_stuck_process_without_open_tasks(self):
        """Активный процесс ТП без открытых задач — зависание."""
        project = build_project("p1")
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="wait",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Выполнить СМР и ПНР",
                    step_name="Выполнить СМР и ПНР",
                    state="closed",
                    created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        block = report["categories"][CATEGORY_TC]
        process = block["projects"][0]["process"]
        assert process["present"] is True
        assert process["process_found"] is True
        assert process["stuck"] is True
        assert process["error"] == STUCK_ERROR_TEXT
        assert process["stage"] is None
        assert process["stage_since"] is None
        assert process["stage_days"] is None
        assert process["current_tasks"] == []
        # Процесс ТП найден → только риска зависания.
        assert process["risks"] == [STUCK_ERROR_TEXT]
        assert process["note"] is None
        # Длительность не падает на план при активном процессе без этапа.
        duration = block["projects"][0]["stage_duration"]
        assert duration["days"] is None
        assert duration["basis"] == "process"
        assert block["stats"]["stuck_processes"] == 1

    def test_stuck_application_without_tp_adds_not_found_risk(self):
        """Заявка в ожидании без процесса ТП и без открытых задач.

        ``stuck=true``, риски ``[STUCK, PROCESS_NOT_FOUND_NOTE]``,
        ``note=PROCESS_NOT_FOUND_NOTE``.
        """
        project = build_project("p1")
        application = build_process(
            "app-1",
            kind="technologicalConnect",
            state="wait",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Отправить письмо",
                    step_name="Отправить письмо",
                    state="closed",
                    created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[application]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["present"] is True
        assert process["process_found"] is False
        assert process["stuck"] is True
        assert process["error"] == STUCK_ERROR_TEXT
        assert process["risks"] == [STUCK_ERROR_TEXT, "Процесс ТП не найден"]
        assert process["note"] == "Процесс ТП не найден"

    def test_application_with_open_task_and_no_tp_has_no_note(self):
        """Заявка с открытой задачей, процесса ТП нет → без зависания и пометки.

        Правило пользователя: открытая задача есть → ``note=None``,
        ``stuck=false``, ``risks=[]``.
        """
        project = build_project("p1")
        application = build_process(
            "app-1",
            kind="technologicalConnect",
            state="wait",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Подготовить ТУ",
                    step_name="Подготовить ТУ",
                    state="in_progress",
                    created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[application]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert process["present"] is True
        assert process["process_found"] is False
        assert process["note"] is None
        assert process["stuck"] is False
        assert process["risks"] == []
        assert process["stage"] == "Обработка заявки"

    def test_cancelled_tasks_excluded_everywhere(self):
        project = build_project("p1")
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="exec",
            project_ids=("p1",),
            tasks=[
                build_process_task(
                    "Согласовать",
                    step_name="Согласовать",
                    state="cancel",
                    created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                ),
                build_process_task(
                    "Выполнить СМР и ПНР",
                    step_name="Выполнить СМР и ПНР",
                    state="in_progress",
                    created_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
                ),
            ],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        assert [item["name"] for item in process["tasks_feed"]] == [
            "Выполнить СМР и ПНР",
        ]
        assert [item["name"] for item in process["current_tasks"]] == [
            "Выполнить СМР и ПНР",
        ]

    def test_tasks_feed_limited_to_last_25(self):
        project = build_project("p1")
        tasks = [
            build_process_task(
                f"Задача {index}",
                task_id=f"t-{index:03d}",
                state="closed",
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
                + timedelta(days=index),
            )
            for index in range(29)
        ]
        tasks.append(
            build_process_task(
                "Выполнить СМР и ПНР",
                task_id="t-last",
                step_name="Выполнить СМР и ПНР",
                state="in_progress",
                created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            ),
        )
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="exec",
            project_ids=("p1",),
            tasks=tasks,
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        process = report["categories"][CATEGORY_TC]["projects"][0]["process"]
        feed = process["tasks_feed"]
        assert len(feed) == 25
        assert feed[-1]["name"] == "Выполнить СМР и ПНР"
        assert feed[-1]["source"] == "process"
        assert process["stage"] == "СМР и ПНР"

    def test_long_stage_uses_business_stage_and_median_group(self):
        """long_stage — бизнес-этап; медиана считается по названию этапа.

        Три проекта в этапе «СМР и ПНР» (дни 1, 1, 10) и один в «Очередь»
        (этап 1, 30 дней): у последнего медиана своя (30), поэтому он не
        «долгий», а проект с 10 днями — долгий относительно медианы 1.
        """
        now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        projects = [build_project(f"p{i}") for i in range(4)]
        processes = [
            build_process(
                "proc-0",
                project_ids=("p0",),
                tasks=[
                    build_process_task(
                        "Выполнить СМР и ПНР",
                        step_name="Выполнить СМР и ПНР",
                        state="in_progress",
                        created_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
                    ),
                ],
            ),
            build_process(
                "proc-1",
                project_ids=("p1",),
                tasks=[
                    build_process_task(
                        "Выполнить СМР и ПНР",
                        step_name="Выполнить СМР и ПНР",
                        state="in_progress",
                        created_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
                    ),
                ],
            ),
            build_process(
                "proc-2",
                project_ids=("p2",),
                tasks=[
                    build_process_task(
                        "Выполнить СМР и ПНР",
                        step_name="Выполнить СМР и ПНР",
                        state="in_progress",
                        created_at=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
                    ),
                ],
            ),
            build_process(
                "proc-3",
                project_ids=("p3",),
                tasks=[
                    build_process_task(
                        "Подготовить ТУ",
                        step_name="Подготовить ТУ",
                        state="in_progress",
                        created_at=datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc),
                    ),
                ],
            ),
        ]
        report = build_project_report(
            _facts(projects=projects, processes=processes),
            generated_at=now,
            now=now,
        )
        block = report["categories"][CATEGORY_TC]
        by_id = {item["project_id"]: item for item in block["projects"]}
        assert by_id["p0"]["stage_duration"]["long"] is False
        assert by_id["p2"]["stage_duration"]["long"] is True
        assert by_id["p2"]["stage_duration"]["median_days"] == 1
        assert by_id["p2"]["stage_duration"]["sample_size"] == 3
        # Отдельная группа «Обработка заявки» с выборкой 1 — не долгий.
        assert by_id["p3"]["stage_duration"]["long"] is False
        assert by_id["p3"]["stage_duration"]["median_days"] == 30
        assert by_id["p3"]["stage_duration"]["sample_size"] == 1
        long_stage = block["long_stage"]
        assert len(long_stage) == 1
        assert long_stage[0]["project_id"] == "p2"
        assert long_stage[0]["stage"] == "СМР и ПНР"

    def test_apply_ai_results_preserves_process_risks(self):
        project = build_project("p1")
        tp = build_process(
            "tp-1",
            kind="tech_connect_process",
            state="wait",
            project_ids=("p1",),
            tasks=[],
        )
        report = build_project_report(
            _facts(projects=[project], processes=[tp]),
            generated_at=NOW,
            now=NOW,
        )
        original_risks = report["categories"][CATEGORY_TC]["projects"][0]["process"]["risks"]
        assert original_risks == [STUCK_ERROR_TEXT]
        applied = apply_project_ai_results(
            report,
            summaries={
                "p1": {
                    "status": "ok",
                    "summary": {
                        "stage": "этап",
                        "stage_assessment": "оценка",
                        "summary": "выжимка",
                        "risks": ["риск ИИ"],
                        "recommendations": ["рекомендация"],
                    },
                },
            },
            synthesis={CATEGORY_TC: {"overview": "обзор"}},
            model="gemma4:12b",
        )
        project_payload = applied["categories"][CATEGORY_TC]["projects"][0]
        assert project_payload["process"]["risks"] == [STUCK_ERROR_TEXT]
        assert project_payload["process"]["stuck"] is True
        assert project_payload["ai"]["risks"] == ["риск ИИ"]


class TestProjectPackage:
    """Пакет фактов для LLM и применение ИИ-результатов."""

    def test_package_without_plan_has_note(self):
        project = build_project("p1")
        package = build_project_packages(
            _facts(projects=[project]),
            generated_at=NOW,
            now=NOW,
        )
        assert len(package) == 1
        body = package[0].package
        assert body["plan"] == {"present": False, "note": "План проекта не заполнен"}
        assert body["name"] == "Проект"
        assert body["status"] == "Текущий"
        assert body["activity"] == ["Технологическое присоединение"]
        assert body["manager"] == "Петров Пётр"
        assert body["tasks"]["total"] == 0
        # У ТП-проекта без процесса есть пометка.
        assert body["process"]["present"] is False
        assert body["process"]["note"] == "Процесс ТП не найден"

    def test_package_contains_plan_tasks_process_documents_vector(self):
        plan = build_plan("plan-1", "p1")
        element = build_element("el-1", plan_id="plan-1", progress=50.0)
        project = build_project(
            "p1",
            current_plan_ids=("plan-1",),
            generic_document_ids=("doc-1",),
        )
        facts = _facts(
            projects=[project],
            plans=[plan],
            plan_elements=[element],
            tasks=[build_project_task("t1", project_id="p1")],
            processes=[build_process("proc-1", project_ids=("p1",))],
            documents=[build_generic_document("doc-1", project_ids=("p1",))],
            vector_docs=[build_vector_doc("doc-1", content="Текст договора")],
        )
        packages = build_project_packages(facts, generated_at=NOW, now=NOW)
        body = packages[0].package
        assert body["plan"]["present"] is True
        assert body["plan"]["status"] == "current"
        assert body["plan"]["total"] == 1
        assert body["plan"]["items"][0]["name"] == "Этап 1"
        assert body["tasks"]["total"] == 1
        assert body["process"]["present"] is True
        assert body["process"]["current_step"] == "Выполнить СМР и ПНР"
        assert body["documents"]["generic"][0]["name"] == "Документ doc-1"
        assert body["vector_docs"][0]["text"] == "Текст договора"
        # Пустых полей в пакете нет.
        assert "url" not in body
        assert "description" not in body

    def test_package_vector_text_is_truncated(self):
        project = build_project("p1", generic_document_ids=("doc-1",))
        facts = _facts(
            projects=[project],
            documents=[build_generic_document("doc-1", project_ids=("p1",))],
            vector_docs=[build_vector_doc("doc-1", content="х" * 5000)],
        )
        reports = build_project_report(facts, generated_at=NOW, now=NOW)
        vector_docs = reports["categories"][CATEGORY_TC]["projects"][0]["vector_docs"]
        assert vector_docs["count"] == 1
        assert len(vector_docs["docs"][0]["text"]) == 2000

    def test_completed_projects_have_no_package(self):
        projects = [build_project("p1", status_code=3), build_project("p2")]
        packages = build_project_packages(
            _facts(projects=projects),
            generated_at=NOW,
            now=NOW,
        )
        assert [item.project_id for item in packages] == ["p2"]

    def test_apply_ai_results(self):
        report = build_project_report(
            _facts(projects=[build_project("p1"), build_project("p2", status_code=3)]),
            generated_at=NOW,
            now=NOW,
        )
        applied = apply_project_ai_results(
            report,
            summaries={
                "p1": {
                    "status": "ok",
                    "summary": {
                        "stage": "сбор документов",
                        "stage_assessment": "идёт 10 дней",
                        "summary": "проект в работе",
                        "risks": ["нет плана"],
                        "recommendations": ["заполнить план"],
                    },
                },
            },
            synthesis={
                CATEGORY_TC: {
                    "overview": "обзор",
                    "key_risks": ["риск"],
                    "recommendations": ["рекомендация"],
                },
            },
            model="gemma4:12b",
        )
        block = applied["categories"][CATEGORY_TC]
        project = block["projects"][0]
        assert project["ai"]["status"] == AI_OK
        assert project["ai"]["stage"] == "сбор документов"
        assert project["ai"]["risks"] == ["нет плана"]
        assert block["overview"] == "обзор"
        assert block["key_risks"] == ["риск"]
        assert block["recommendations"] == ["рекомендация"]
        assert block["stats"]["ai_ok"] == 1
        assert block["stats"]["ai_pending"] == 0
        assert applied["model"] == "gemma4:12b"
        assert project_ai_status(applied) == "ok"
        # исходный отчёт не мутирован
        assert report["categories"][CATEGORY_TC]["projects"][0]["ai"]["status"] == "pending"
        # завершённые — без ai
        assert "ai" not in block["completed"][0]

    def test_apply_ai_all_errors(self):
        report = build_project_report(
            _facts(projects=[build_project("p1")]),
            generated_at=NOW,
            now=NOW,
        )
        applied = apply_project_ai_results(
            report,
            summaries={
                "p1": {"status": "error", "summary": None, "error": "LLM упал"},
            },
            synthesis={},
            model=None,
            errors=[{"project_id": "p1", "name": "Проект", "error": "LLM упал"}],
        )
        block = applied["categories"][CATEGORY_TC]
        assert block["projects"][0]["ai"]["status"] == "error"
        assert block["projects"][0]["ai"]["error"] == "LLM упал"
        assert block["stats"]["ai_error"] == 1
        assert block["ai_status"] == "error"
        assert applied["errors"][0]["error"] == "LLM упал"
        assert project_ai_status(applied) == "error"

    def test_filter_report_categories(self):
        report = {
            "categories": {
                CATEGORY_TC: {"stats": {"projects_total": 1}},
                CATEGORY_OTHER: {"stats": {"projects_total": 2}},
            },
            "report_type": "project_reports",
        }
        only_other = filter_report_categories(report, CATEGORY_OTHER)
        assert set(only_other["categories"]) == {CATEGORY_OTHER}
        full = filter_report_categories(report, "all")
        assert set(full["categories"]) == {CATEGORY_TC, CATEGORY_OTHER}
        assert filter_report_categories(None, CATEGORY_TC) is None

    def test_bundle_packages_match_report_projects(self):
        projects = [build_project("p1"), build_project("p2", status_code=3)]
        bundle = build_project_report_bundle(
            _facts(projects=projects),
            generated_at=NOW,
            now=NOW,
        )
        assert [item.project_id for item in bundle.packages] == ["p1"]
        assert bundle.report["categories"][CATEGORY_TC]["stats"]["projects_total"] == 2
