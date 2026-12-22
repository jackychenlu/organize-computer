"""README 與 CI 寫的 Python 版本要跟程式的 MIN_PYTHON 一致。"""

import re

import yaml

from organize_computer.scan import MIN_PYTHON, PROJECT_ROOT


def test_readme_states_minimum_python():
    text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    found = re.findall(r"Python (\d+)\.(\d+) 以上", text)
    assert found
    assert {(int(a), int(b)) for a, b in found} == {MIN_PYTHON}


def test_ci_covers_minimum_python_and_windows():
    workflow = yaml.safe_load((PROJECT_ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["pytest"]["strategy"]["matrix"]
    versions = [tuple(int(n) for n in v.split(".")) for v in matrix["python"]]
    assert min(versions) == MIN_PYTHON
    assert {"ubuntu-latest", "windows-latest"} <= set(matrix["os"])
