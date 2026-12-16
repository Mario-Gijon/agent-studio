from pathlib import Path

from agent_studio.plans.importer import validate_directory

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = REPOSITORY_ROOT / "tests" / "fixtures" / "as08-demo"


def test_as08_demo_plan_is_valid_dependent_and_uses_only_standard_library_checks() -> None:
    plan = validate_directory(FIXTURE_ROOT / "plan")

    assert plan.topological_order == ["DEMO.01", "DEMO.02"]
    assert plan.manifest["git"]["target_branch"] == "feat/as08-demo-task-list"
    assert plan.manifest["git"]["auto_merge"] is False
    assert plan.manifest["defaults"]["model"] == "gpt-6-luna"
    assert plan.manifest["defaults"]["max_correction_cycles"] == 1
    assert plan.manifest["milestones"][1]["depends_on"] == ["DEMO.01"]
    for milestone in plan.manifest["milestones"]:
        command = milestone["validation"]["commands"][0]["command"]
        assert command.startswith("python3 -m unittest ")


def test_as08_demo_source_has_no_prepublished_implementation() -> None:
    project = FIXTURE_ROOT / "project"

    assert sorted(path.name for path in project.iterdir()) == ["README.md", "acceptance_tests"]
    implementations = ("task_core.py", "task_store.py", "task_cli.py")
    assert not any((project / name).exists() for name in implementations)
    assert (project / "acceptance_tests" / "test_core.py").is_file()
    assert (project / "acceptance_tests" / "test_persistence_cli.py").is_file()
