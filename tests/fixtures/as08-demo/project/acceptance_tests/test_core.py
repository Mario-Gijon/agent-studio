import unittest

from task_core import add_task, filter_tasks, set_completed


class TaskCoreAcceptanceTests(unittest.TestCase):
    def test_create_normalizes_title_and_returns_new_data(self):
        source = []
        result = add_task(source, "  Revisar plan  ", task_id="task-1")
        self.assertEqual(source, [])
        self.assertEqual(
            result,
            [{"id": "task-1", "title": "Revisar plan", "completed": False}],
        )

    def test_create_rejects_empty_titles_and_duplicate_ids(self):
        with self.assertRaises(ValueError):
            add_task([], "  ", task_id="task-1")
        tasks = add_task([], "Una tarea", task_id="task-1")
        with self.assertRaises(ValueError):
            add_task(tasks, "Otra tarea", task_id="task-1")

    def test_completion_and_filters_preserve_order_without_mutating_input(self):
        tasks = [
            {"id": "task-1", "title": "Primera", "completed": False},
            {"id": "task-2", "title": "Segunda", "completed": False},
        ]
        completed = set_completed(tasks, "task-2", True)
        self.assertFalse(tasks[1]["completed"])
        self.assertEqual([item["id"] for item in filter_tasks(completed, "open")], ["task-1"])
        self.assertEqual([item["id"] for item in filter_tasks(completed, "done")], ["task-2"])
        self.assertEqual([item["id"] for item in filter_tasks(completed)], ["task-1", "task-2"])

    def test_completion_rejects_unknown_id_and_non_boolean_state(self):
        tasks = [{"id": "task-1", "title": "Primera", "completed": False}]
        with self.assertRaises(KeyError):
            set_completed(tasks, "missing", True)
        with self.assertRaises(ValueError):
            set_completed(tasks, "task-1", 1)

    def test_filter_rejects_unknown_state(self):
        with self.assertRaises(ValueError):
            filter_tasks([], "archived")


if __name__ == "__main__":
    unittest.main()
