"""dep_tracer records, per test, the files it depended on, and marks a test always-rerun when it cannot see them all.

The planted cases run in a nested pytest over a throwaway repository (`_make_repo`), so each case
has exactly one expected dependency set. Run alone: `python3 -m pytest -p no:xdist scripts/tests/test_dep_tracer.py`.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import dep_tracer

TESTS_DIR = Path(__file__).resolve().parent
REPO = TESTS_DIR.parent.parent

OUTCOME_SAMPLE = [
    *(f"scripts/tests/test_argv_text.py::{name}" for name in (
        "test_plain_text_returned_verbatim", "test_at_file_returns_contents", "test_double_at_is_an_escaped_literal",
        "test_escaped_literal_is_never_probed_as_a_path", "test_missing_file_raises_naming_the_path_and_the_escape",
        "test_a_realistically_long_path_is_named_in_full", "test_a_payload_far_above_path_max_is_still_truncated",
        "test_the_two_bounds_are_separate_and_derived", "test_bare_at_raises",
        "test_directory_reference_raises_rather_than_leaking_an_oserror",
        "test_non_utf8_file_raises_cleanly_not_a_unicodedecodeerror", "test_none_stays_none",
        "test_empty_string_stays_empty_string", "test_file_contents_beginning_with_at_are_returned_untouched",
        "test_file_contents_are_rstripped", "test_list_none_stays_none", "test_list_empty_stays_empty",
        "test_list_is_element_wise", "test_list_propagates_a_missing_reference",
        "test_staged_text_round_trips_through_read_arg_text", "test_staged_reference_is_short_enough_for_argv",
    )),
    *(f"scripts/tests/test_backlog_title_parse.py::{name}" for name in (
        "test_multi_span_target_parses_intact", "test_single_span_target_unwrapped", "test_worklist_title_is_issue_title",
    )),
    *(f"scripts/tests/test_band_throttle.py::{name}" for name in (
        "test_records_and_reads_back_a_band", "test_sessions_do_not_share_a_stamp",
        "test_prefix_keeps_stamps_as_files_in_a_shared_directory", "test_session_id_cannot_escape_the_root",
        "test_empty_session_id_gets_a_stable_name", "test_unwritable_root_does_not_raise_and_reads_as_never_fired",
        "test_corrupt_stamp_reads_as_never_fired", "test_stamp_replaced_by_a_directory_reads_as_never_fired",
        "test_write_prunes_stamps_past_the_age_limit", "test_pruning_leaves_recent_stamps_alone",
        "test_pruning_only_touches_its_own_prefix",
    )),
    *(f"scripts/tests/test_budget_calibration.py::{name}" for name in (
        "test_group_by_kind_tier_counts_and_stats", "test_percentile_single_and_empty",
        "test_kind_tier_skips_rows_without_cost", "test_task_type_excludes_in_thread_rows",
        "test_flag_raises_when_p90_over_tier", "test_flag_lowers_when_median_far_below_tier",
        "test_no_flag_below_min_samples", "test_no_flag_for_unknown_tier",
        "test_check_flags_and_exits_nonzero", "test_check_silent_when_calibrated", "test_report_prints_both_groups",
    )),
    "scripts/tests/test_ast_purity.py::test_import_subprocess_is_impure",
    "scripts/tests/test_codeowners.py::test_codeowners_file_exists",
    "scripts/tests/test_codeowners.py::test_protected_core_glob_is_owned[/CLAUDE.md]",
    "scripts/tests/test_codeowners.py::test_protected_core_glob_is_owned[/skills/]",
]

PLANTED = {
    "conftest.py": "",
    # c01: an imported module
    "c01_mod.py": "def f():\n    return 1\n",
    "test_c01_import.py": "import c01_mod\n\n\ndef test_it():\n    assert c01_mod.f() == 1\n",
    # c02: a data file read
    "data/c02.txt": "hello",
    "test_c02_data.py": (
        "from pathlib import Path\n\n\ndef test_it():\n"
        "    assert (Path(__file__).parent / 'data' / 'c02.txt').read_text() == 'hello'\n"
    ),
    # c03: a Python subprocess that imports a helper
    "c03_helper.py": "VALUE = 3\n",
    "c03_script.py": "import c03_helper\nprint(c03_helper.VALUE)\n",
    "test_c03_subproc.py": (
        "import subprocess\nimport sys\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    here = Path(__file__).parent\n"
        "    out = subprocess.run([sys.executable, str(here / 'c03_script.py')], cwd=here,\n"
        "                         capture_output=True, text=True, check=True)\n"
        "    assert out.stdout.strip() == '3'\n"
    ),
    # c04: a shell script
    "c04.sh": "echo hi\n",
    "test_c04_shell.py": (
        "import subprocess\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    here = Path(__file__).parent\n"
        "    subprocess.run(['bash', str(here / 'c04.sh')], cwd=here, capture_output=True, check=True)\n"
    ),
    # c05: a Python child started without the tracer variables
    "test_c05_env.py": (
        "import os\nimport subprocess\nimport sys\n\n\ndef test_it():\n"
        "    subprocess.run([sys.executable, '-c', 'print(1)'], env={'PATH': os.environ.get('PATH', '')},\n"
        "                   capture_output=True, check=True)\n"
    ),
    # c06: os.system on a shell script
    "c06.sh": "echo hi\n",
    "test_c06_system.py": (
        "import os\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    assert os.system(f\"bash {Path(__file__).parent / 'c06.sh'}\") == 0\n"
    ),
    # c07: a multiprocessing child (forked) that reads a file
    "c07.txt": "x",
    "test_c07_fork.py": (
        "import multiprocessing\nfrom pathlib import Path\n\n\n"
        "def _read(path):\n    Path(path).read_text()\n\n\n"
        "def test_it():\n"
        "    proc = multiprocessing.get_context('fork').Process(target=_read, args=(str(Path(__file__).parent / 'c07.txt'),))\n"
        "    proc.start()\n    proc.join()\n    assert proc.exitcode == 0\n"
    ),
    # c08: a subdirectory listing
    "listed/a.txt": "a",
    "listed/b.txt": "b",
    "test_c08_listing.py": (
        "import os\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    assert sorted(os.listdir(Path(__file__).parent / 'listed')) == ['a.txt', 'b.txt']\n"
    ),
    # c09-c11: tree-wide reads
    "test_c09_root_listing.py": "import os\nfrom pathlib import Path\n\n\ndef test_it():\n    assert os.listdir(Path(__file__).parent)\n",
    "test_c10_walk.py": "import os\nfrom pathlib import Path\n\n\ndef test_it():\n    assert list(os.walk(Path(__file__).parent))\n",
    "test_c11_rglob.py": "from pathlib import Path\n\n\ndef test_it():\n    assert list(Path(__file__).parent.rglob('*.txt'))\n",
    # c12: git against the repository
    "test_c12_git.py": (
        "import subprocess\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    try:\n        subprocess.run(['git', '-C', str(Path(__file__).parent), 'status', '--short'], capture_output=True)\n"
        "    except FileNotFoundError:\n        pass\n"
    ),
    # c13: a two-level import chain
    "c13_b.py": "LIMIT = 3\n",
    "c13_a.py": "from c13_b import LIMIT\n",
    "test_c13_chain.py": "import c13_a\n\n\ndef test_it():\n    assert c13_a.LIMIT == 3\n",
    # c14: existence probes
    "c14_present.txt": "data",
    "test_c14a_present.py": "from pathlib import Path\n\n\ndef test_it():\n    assert (Path(__file__).parent / 'c14_present.txt').exists()\n",
    "test_c14b_absent.py": "from pathlib import Path\n\n\ndef test_it():\n    assert not (Path(__file__).parent / 'c14_absent.txt').exists()\n",
    "test_c14c_dir.py": "from pathlib import Path\n\n\ndef test_it():\n    assert (Path(__file__).parent / 'listed').is_dir()\n",
    # c15: a size probe
    "c15.bin": "1234",
    "test_c15_size.py": "import os\nfrom pathlib import Path\n\n\ndef test_it():\n    assert os.path.getsize(Path(__file__).parent / 'c15.bin') > 0\n",
    # c16: sqlite
    "test_c16_sqlite.py": (
        "import sqlite3\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    sqlite3.connect(str(Path(__file__).parent / 'c16.db')).close()\n"
    ),
    "test_c16b_memory.py": "import sqlite3\n\n\ndef test_it():\n    sqlite3.connect(':memory:').close()\n",
    # c17: a conftest imports the module the test's import chain also reaches
    "c17/conftest.py": "import c17_b  # noqa: F401\n",
    "c17/c17_b.py": "LIMIT = 1\n",
    "c17/c17_a.py": "from c17_b import LIMIT\n",
    "c17/test_c17.py": "import c17_a\n\n\ndef test_it():\n    assert c17_a.LIMIT == 1\n",
    # c18: a computed import
    "c18_x.py": "VALUE = 1\n",
    "c18_mod.py": "import importlib\n\n\ndef load(suffix):\n    return importlib.import_module('c18_' + suffix)\n",
    "test_c18_dynamic.py": "import c18_mod\n\n\ndef test_it():\n    assert c18_mod.load('x').VALUE == 1\n",
    # c20: a module-scoped fixture reads a file; only its users depend on it
    "c20/c20.txt": "d",
    "c20/conftest.py": (
        "from pathlib import Path\n\nimport pytest\n\n\n@pytest.fixture(scope='module')\n"
        "def c20_data():\n    return (Path(__file__).parent / 'c20.txt').read_text()\n"
    ),
    "c20/test_c20.py": (
        "def test_first(c20_data):\n    assert c20_data == 'd'\n\n\n"
        "def test_second(c20_data):\n    assert c20_data == 'd'\n\n\ndef test_third():\n    assert True\n"
    ),
    # c21: a file the test writes itself and then reads is an output, not an input
    "test_c21_write.py": (
        "from pathlib import Path\n\n\ndef test_it():\n"
        "    out = Path(__file__).parent / 'c21_out.txt'\n    out.write_text('x')\n    assert out.read_text() == 'x'\n"
    ),
    # p1: reads made while a test module is imported (collection time)
    "p1data/value.txt": "v",
    "p1data/cases.json": "[1, 2]",
    "test_p1_modread.py": (
        "from pathlib import Path\n\nTEXT = (Path(__file__).parent / 'p1data' / 'value.txt').read_text()\n\n\n"
        "def test_it():\n    assert TEXT\n"
    ),
    "test_p1_param.py": (
        "import json\nfrom pathlib import Path\n\nimport pytest\n\n"
        "CASES = json.loads((Path(__file__).parent / 'p1data' / 'cases.json').read_text())\n\n\n"
        "@pytest.mark.parametrize('n', CASES)\ndef test_it(n):\n    assert n\n"
    ),
    # p2: a module loaded by path at module level reads a data file
    "p2_loaded.py": "from pathlib import Path\n\nTEXT = Path(__file__).with_suffix('.txt').read_text()\n",
    "p2_loaded.txt": "t",
    "test_p2_loaded.py": (
        "import importlib.util\nfrom pathlib import Path\n\n"
        "spec = importlib.util.spec_from_file_location('p2_loaded', Path(__file__).parent / 'p2_loaded.py')\n"
        "mod = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(mod)\n\n\n"
        "def test_it():\n    assert mod.TEXT\n"
    ),
    # p3: a module lists a directory when it is imported; the import happens inside two tests
    "p3_plugins/a.txt": "a",
    "p3_reg.py": "import os\nfrom pathlib import Path\n\nNAMES = sorted(os.listdir(Path(__file__).parent / 'p3_plugins'))\n",
    "test_p3_lazy.py": (
        "def test_first():\n    import p3_reg\n    assert p3_reg.NAMES == ['a.txt']\n\n\n"
        "def test_second():\n    import p3_reg\n    assert p3_reg.NAMES == ['a.txt']\n"
    ),
    # p4: import candidates that were passed over or missed
    "test_p4_optional.py": (
        "try:\n    import p4_opt\nexcept ImportError:\n    p4_opt = None\n\n\ndef test_it():\n    assert p4_opt is None\n"
    ),
    "p4s/p4_shadow.py": "VALUE = 1\n",
    "p4s/test_p4_shadow.py": "import p4_shadow\n\n\ndef test_it():\n    assert p4_shadow.VALUE == 1\n",
    # p5: Python children the tracer cannot see
    "p5_script.py": "print('isolated')\n",
    "test_p5_isolated.py": (
        "import subprocess\nimport sys\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    script = Path(__file__).parent / 'p5_script.py'\n"
        "    subprocess.run([sys.executable, '-I', str(script)], cwd=str(script.parent), capture_output=True, check=True)\n"
    ),
    "test_p5_log_identity.py": (
        "import shlex\nimport subprocess\nimport sys\n\n\ndef test_it(tmp_path):\n"
        "    subprocess.run([sys.executable, '-c', 'import os; os._exit(0)'], cwd=str(tmp_path), check=True)\n"
        "    subprocess.run(['bash', '-c', shlex.quote(sys.executable) + ' -c pass; :'], cwd=str(tmp_path), check=True)\n"
    ),
    # p6: a multiprocessing spawn child
    "p6_worker.py": "def noop():\n    pass\n",
    "test_p6_spawn.py": (
        "import multiprocessing\n\nimport p6_worker\n\n\ndef test_it():\n"
        "    proc = multiprocessing.get_context('spawn').Process(target=p6_worker.noop)\n"
        "    proc.start()\n    proc.join()\n    assert proc.exitcode == 0\n"
    ),
    # p7: a non-Python child learns the repository only through its environment
    "test_p7_env_child.py": (
        "import os\nimport subprocess\nfrom pathlib import Path\n\n\ndef test_it():\n"
        "    env = {'PATH': os.environ.get('PATH', ''), 'CORE_DIR': str(Path(__file__).parent)}\n"
        "    subprocess.run(['bash', '-c', 'true'], cwd='/', env=env, check=True)\n"
    ),
    # p8: a name that merely contains an ignored directory name
    "data/my__pycache__notes.txt": "n",
    "test_p8_name.py": (
        "from pathlib import Path\n\n\ndef test_it():\n"
        "    assert (Path(__file__).parent / 'data' / 'my__pycache__notes.txt').read_text() == 'n'\n"
    ),
    # p9: a module-scoped fixture requested only through getfixturevalue
    "p9/p9.txt": "d",
    "p9/conftest.py": (
        "from pathlib import Path\n\nimport pytest\n\n\n@pytest.fixture(scope='module')\n"
        "def p9_data():\n    return (Path(__file__).parent / 'p9.txt').read_text()\n"
    ),
    "p9/test_p9.py": (
        "def test_first(request):\n    assert request.getfixturevalue('p9_data') == 'd'\n\n\n"
        "def test_second(request):\n    assert request.getfixturevalue('p9_data') == 'd'\n"
    ),
    # q1: a value cached by repository code while one test runs is used by the later tests
    "q1data/table.txt": "t",
    "q1_cache.py": (
        "import functools\nfrom pathlib import Path\n\n\n@functools.lru_cache(maxsize=None)\n"
        "def _table():\n    return (Path(__file__).parent / 'q1data' / 'table.txt').read_text()\n\n\n"
        "def lookup():\n    return _table()\n"
    ),
    "test_q1_cache.py": (
        "import q1_cache\n\n\ndef test_first():\n    assert q1_cache.lookup() == 't'\n\n\n"
        "def test_second():\n    assert q1_cache.lookup() == 't'\n"
    ),
    "test_q1b_cache.py": "import q1_cache\n\n\ndef test_other_file():\n    assert q1_cache.lookup() == 't'\n",
    # q2: a module loaded by path and kept by a cached loader
    "q2_loaded.txt": "t",
    "q2_loaded.py": "from pathlib import Path\n\nTEXT = Path(__file__).with_suffix('.txt').read_text()\n",
    "q2_loader.py": (
        "import functools\nimport importlib.util\nfrom pathlib import Path\n\n\n@functools.lru_cache(maxsize=None)\n"
        "def load():\n"
        "    spec = importlib.util.spec_from_file_location('q2_loaded', Path(__file__).parent / 'q2_loaded.py')\n"
        "    mod = importlib.util.module_from_spec(spec)\n    spec.loader.exec_module(mod)\n    return mod\n\n\n"
        "def text():\n    return load().TEXT\n"
    ),
    "test_q2_loader.py": (
        "import q2_loader\n\n\ndef test_first():\n    assert q2_loader.text() == 't'\n\n\n"
        "def test_second():\n    assert q2_loader.text() == 't'\n"
    ),
    # s1: a module loaded by path whose own top level loads another module by path
    "s1_inner.txt": "t",
    "s1_inner.py": "from pathlib import Path\n\nTEXT = Path(__file__).with_suffix('.txt').read_text()\n",
    "s1_mid.py": (
        "import importlib.util\nfrom pathlib import Path\n\n"
        "_spec = importlib.util.spec_from_file_location('s1_inner', Path(__file__).parent / 's1_inner.py')\n"
        "inner = importlib.util.module_from_spec(_spec)\n_spec.loader.exec_module(inner)\n"
    ),
    "s1_loader.py": (
        "import functools\nimport importlib.util\nfrom pathlib import Path\n\n\n@functools.lru_cache(maxsize=None)\n"
        "def mid():\n"
        "    spec = importlib.util.spec_from_file_location('s1_mid', Path(__file__).parent / 's1_mid.py')\n"
        "    mod = importlib.util.module_from_spec(spec)\n    spec.loader.exec_module(mod)\n    return mod\n\n\n"
        "def text():\n    return mid().inner.TEXT\n"
    ),
    "test_s1_loader.py": (
        "import s1_loader\n\n\ndef test_first():\n    assert s1_loader.text() == 't'\n\n\n"
        "def test_second():\n    assert s1_loader.text() == 't'\n"
    ),
    # s2: a conftest fixture caches its own read
    "s2/s2data.txt": "t",
    "s2/conftest.py": (
        "from pathlib import Path\n\nimport pytest\n\n_CACHE = {}\n\n\n@pytest.fixture\n"
        "def s2_data():\n    if 'd' not in _CACHE:\n"
        "        _CACHE['d'] = (Path(__file__).parent / 's2data.txt').read_text()\n    return _CACHE['d']\n"
    ),
    "s2/test_s2.py": (
        "def test_first(s2_data):\n    assert s2_data == 't'\n\n\n"
        "def test_second(s2_data):\n    assert s2_data == 't'\n"
    ),
    # s3: a function-scoped fixture defined in the test module caches its own read in a module global
    "s3data.txt": "t",
    "test_s3_module_fixture.py": (
        "from pathlib import Path\n\nimport pytest\n\n_CACHE = {}\n\n\n@pytest.fixture\n"
        "def s3_data():\n    if 'd' not in _CACHE:\n"
        "        _CACHE['d'] = (Path(__file__).parent / 's3data.txt').read_text()\n    return _CACHE['d']\n\n\n"
        "def test_first(s3_data):\n    assert s3_data == 't'\n\n\n"
        "def test_second(s3_data):\n    assert s3_data == 't'\n"
    ),
    # s4: a decorator defined in another file whose wrapper body caches a read in a module global
    "deco.txt": "t",
    "deco.py": (
        "import functools\nfrom pathlib import Path\n\n_C = {}\n\n\ndef needs(func):\n"
        "    @functools.wraps(func)\n    def wrapper(*args, **kwargs):\n        if 'd' not in _C:\n"
        "            _C['d'] = (Path(__file__).parent / 'deco.txt').read_text()\n"
        "        return func(*args, **kwargs)\n    return wrapper\n"
    ),
    "test_s4_decorated.py": (
        "from deco import needs\n\n\n@needs\ndef test_first():\n    pass\n\n\n"
        "@needs\ndef test_second():\n    pass\n"
    ),
    # s6: a decorator defined in the test file whose wrapper body caches a read in a module global
    "ind.txt": "t",
    "test_s6_infile_deco.py": (
        "import functools\nfrom pathlib import Path\n\n_C = {}\n\n\ndef needs(func):\n"
        "    @functools.wraps(func)\n    def wrapper(*args, **kwargs):\n        if 'd' not in _C:\n"
        "            _C['d'] = (Path(__file__).parent / 'ind.txt').read_text()\n"
        "        return func(*args, **kwargs)\n    return wrapper\n\n\n"
        "@needs\ndef test_first():\n    pass\n\n\n"
        "@needs\ndef test_second():\n    pass\n"
    ),
    # s7, s8: a decorator without functools.wraps, so pytest collects its wrapper as the test itself
    "bare.txt": "t",
    "bare_deco.py": (
        "from pathlib import Path\n\n_C = {}\n\n\ndef needs(func):\n"
        "    def wrapper():\n        if 'd' not in _C:\n"
        "            _C['d'] = (Path(__file__).parent / 'bare.txt').read_text()\n"
        "        return func()\n    return wrapper\n"
    ),
    "test_s7_bare_deco_other_file.py": (
        "from bare_deco import needs\n\n\n@needs\ndef test_first():\n    pass\n\n\n"
        "@needs\ndef test_second():\n    pass\n"
    ),
    "bare_in.txt": "t",
    "test_s8_bare_deco_in_file.py": (
        "from pathlib import Path\n\n_C = {}\n\n\ndef needs(func):\n"
        "    def wrapper():\n        if 'd' not in _C:\n"
        "            _C['d'] = (Path(__file__).parent / 'bare_in.txt').read_text()\n"
        "        return func()\n    return wrapper\n\n\n"
        "@needs\ndef test_first():\n    pass\n\n\n"
        "@needs\ndef test_second():\n    pass\n"
    ),
    # s9: a test body caches its own direct read in a module global that a sibling test then uses
    "own.txt": "t",
    "test_s9_own_read.py": (
        "from pathlib import Path\n\n_C = {}\n\n\ndef test_first():\n"
        "    _C['d'] = (Path(__file__).parent / 'own.txt').read_text()\n\n\n"
        "def test_second():\n    assert _C.get('d', 't') == 't'\n"
    ),
    # s5: methods of a test class using a function-scoped fixture of the test module that caches its read
    "s5data.txt": "t",
    "test_s5_class.py": (
        "from pathlib import Path\n\nimport pytest\n\n_CACHE = {}\n\n\n@pytest.fixture\n"
        "def s5_data():\n    if 'd' not in _CACHE:\n"
        "        _CACHE['d'] = (Path(__file__).parent / 's5data.txt').read_text()\n    return _CACHE['d']\n\n\n"
        "class TestS5:\n    def test_first(self, s5_data):\n        assert s5_data == 't'\n\n"
        "    def test_second(self, s5_data):\n        assert s5_data == 't'\n"
    ),
    # q3: a non-Python child found on PATH inside the repository
    "stubs/q3tool": "#!/bin/sh\nexit 0\n",
    "test_q3_path_stub.py": (
        "import os\nimport subprocess\nfrom pathlib import Path\n\n\ndef test_popen(tmp_path, monkeypatch):\n"
        "    monkeypatch.setenv('PATH', str(Path(__file__).parent / 'stubs') + os.pathsep + os.environ['PATH'])\n"
        "    subprocess.run(['q3tool'], cwd=tmp_path, check=True)\n\n\n"
        "def test_system(tmp_path, monkeypatch):\n"
        "    monkeypatch.setenv('PATH', str(Path(__file__).parent / 'stubs') + os.pathsep + os.environ['PATH'])\n"
        "    monkeypatch.chdir(tmp_path)\n    assert os.system('q3tool') == 0\n"
    ),
    # q4: a Python process outside the test's process chain loses a child
    "test_q4_unlinked_parent.py": (
        "import shlex\nimport subprocess\nimport sys\n\n\ndef test_it(tmp_path):\n"
        "    gen = tmp_path / 'gen.py'\n"
        "    gen.write_text('import os, subprocess, sys\\n'\n"
        "                   'subprocess.run([sys.executable, \"-c\", \"import os; os._exit(0)\"], check=True)\\n')\n"
        "    subprocess.run(['bash', '-c', shlex.quote(sys.executable) + ' ' + shlex.quote(str(gen))],\n"
        "                   cwd=str(tmp_path), check=True)\n"
    ),
}

EXECUTABLE = ("stubs/q3tool",)


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def fsha(path: Path) -> str:
    """The digest the tracer records for a file: content hash and permission bits."""
    return f"{sha(path.read_bytes())}:{path.stat().st_mode & 0o777:o}"


def _make_repo(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if rel in EXECUTABLE:
            path.chmod(0o755)
    return root


def _env(record_dir: Path, root: Path, enabled: bool = True) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in (dep_tracer.CHILD_DIR_ENV, "PYTEST_XDIST_WORKER", "PYTEST_XDIST_WORKER_COUNT",
                        "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST", dep_tracer.ENABLE_ENV)}
    inherited = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != dep_tracer.SITE_DIR]
    env["PYTHONPATH"] = os.pathsep.join([str(TESTS_DIR), *inherited])
    env[dep_tracer.DIR_ENV] = str(record_dir)
    env[dep_tracer.ROOT_ENV] = str(root)
    if enabled:
        env[dep_tracer.ENABLE_ENV] = "1"
    return env


def _pytest(root: Path, record_dir: Path, *args: str, enabled: bool = True, plugin: bool = True):
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(root), *args]
    if plugin:
        cmd[3:3] = ["-p", "dep_tracer"]
    return subprocess.run(cmd, cwd=root, env=_env(record_dir, root, enabled), capture_output=True, text=True, timeout=600)


@pytest.fixture(scope="module")
def traced(tmp_path_factory):
    root = _make_repo(tmp_path_factory.mktemp("planted").resolve(), PLANTED)
    record_dir = tmp_path_factory.mktemp("records")
    run = _pytest(root, record_dir, ".")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    return {"root": root, "records": dep_tracer.load_records(record_dir)}


def _is_import_candidate(rel: str, digest: str) -> bool:
    return digest == "absent" and (rel.endswith(".py") or "." not in rel.rsplit("/", 1)[-1]
                                   or Path(rel).name in dep_tracer._PYTEST_CONFIGS)


def assert_record(traced, nodeid, files, *, reasons=(), probes=None, listings=None):
    record = traced["records"][nodeid]
    assert sorted(record["files"]) == sorted(files)
    assert record["always_rerun"] == sorted(reasons)
    assert {k: v for k, v in record["probes"].items() if not _is_import_candidate(k, v)} == (probes or {})
    assert record["listings"] == (listings or {})
    for rel, digest in record["files"].items():
        assert digest == fsha(traced["root"] / rel)


@pytest.mark.parametrize("name, text", [
    ("pytest.ini", "[pytest]\naddopts = -q\n"),
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q"\n'),
])
def test_pytest_configuration_is_a_data_input_and_new_candidates_invalidate_it(tmp_path, name, text):
    root = _make_repo(tmp_path / "source", {name: text, "sub/test_cfg.py": "def test_it(): pass\n"})
    target = tmp_path / "records"
    done = _pytest(root, target, "sub")
    assert done.returncode == 0, done.stdout[-500:] + done.stderr[-500:]
    record = dep_tracer.load_records(target)["sub/test_cfg.py::test_it"]
    assert not record["always_rerun"]
    assert record["files"][name] == fsha(root / name)
    assert record["probes"]["sub/pytest.ini"] == record["probes"]["sub/conftest.py"] == "absent"
    (root / name).write_text(text + "# edited\n")
    assert record["files"][name] != fsha(root / name)


def test_imported_module_is_recorded(traced):
    assert_record(traced, "test_c01_import.py::test_it", {"conftest.py", "test_c01_import.py", "c01_mod.py"})


def test_data_file_read_is_recorded(traced):
    assert_record(traced, "test_c02_data.py::test_it", {"conftest.py", "test_c02_data.py", "data/c02.txt"})


def test_python_subprocess_helper_recorded(traced):
    assert_record(traced, "test_c03_subproc.py::test_it",
                  {"conftest.py", "test_c03_subproc.py", "c03_script.py", "c03_helper.py"})


def test_shell_script_child_forces_rerun(traced):
    assert_record(traced, "test_c04_shell.py::test_it", {"conftest.py", "test_c04_shell.py"}, reasons=["non-python-subprocess"])


def test_python_child_without_tracer_env_forces_rerun(traced):
    assert_record(traced, "test_c05_env.py::test_it", {"conftest.py", "test_c05_env.py"}, reasons=["child-env-dropped"])


def test_os_system_on_a_script_forces_rerun(traced):
    assert_record(traced, "test_c06_system.py::test_it", {"conftest.py", "test_c06_system.py"}, reasons=["untraced-exec"])


def test_forked_multiprocessing_child_forces_rerun(traced):
    assert_record(traced, "test_c07_fork.py::test_it", {"conftest.py", "test_c07_fork.py"}, reasons=["untraced-fork"])


def test_subdirectory_listing_is_keyed_on_its_names(traced):
    assert_record(traced, "test_c08_listing.py::test_it", {"conftest.py", "test_c08_listing.py"},
                  listings={"listed": sha(b"a.txt\nb.txt")})


@pytest.mark.parametrize("case", ["test_c09_root_listing", "test_c10_walk", "test_c11_rglob"])
def test_tree_wide_reads_force_rerun(traced, case):
    record = traced["records"][f"{case}.py::test_it"]
    assert record["always_rerun"] == ["repo-wide-listing"]
    assert "." in record["listings"]


def test_git_against_the_repository_forces_rerun(traced):
    assert_record(traced, "test_c12_git.py::test_it", {"conftest.py", "test_c12_git.py"}, reasons=["git-repo"])


def test_import_chain_reaches_the_second_level(traced):
    assert_record(traced, "test_c13_chain.py::test_it", {"conftest.py", "test_c13_chain.py", "c13_a.py", "c13_b.py"})


def test_existence_probe_records_present_state_as_content(traced):
    assert_record(traced, "test_c14a_present.py::test_it", {"conftest.py", "test_c14a_present.py"},
                  probes={"c14_present.txt": fsha(traced["root"] / "c14_present.txt")})


def test_existence_probe_records_absent_state(traced):
    assert_record(traced, "test_c14b_absent.py::test_it", {"conftest.py", "test_c14b_absent.py"},
                  probes={"c14_absent.txt": "absent"})


def test_directory_probe_records_dir(traced):
    assert_record(traced, "test_c14c_dir.py::test_it", {"conftest.py", "test_c14c_dir.py"}, probes={"listed": "dir"})


def test_size_probe_records_the_content_hash(traced):
    assert_record(traced, "test_c15_size.py::test_it", {"conftest.py", "test_c15_size.py"}, probes={"c15.bin": fsha(traced["root"] / "c15.bin")})


def test_sqlite_inside_the_repository_forces_rerun(traced):
    assert_record(traced, "test_c16_sqlite.py::test_it", {"conftest.py", "test_c16_sqlite.py"}, reasons=["sqlite3"])


def test_sqlite_in_memory_is_not_a_reason(traced):
    assert_record(traced, "test_c16b_memory.py::test_it", {"conftest.py", "test_c16b_memory.py"})


def test_import_already_loaded_by_a_conftest_is_still_a_dependency(traced):
    assert_record(traced, "c17/test_c17.py::test_it",
                  {"conftest.py", "c17/conftest.py", "c17/test_c17.py", "c17/c17_a.py", "c17/c17_b.py"})


def test_computed_import_name_forces_rerun(traced):
    assert_record(traced, "test_c18_dynamic.py::test_it",
                  {"conftest.py", "test_c18_dynamic.py", "c18_mod.py", "c18_x.py"}, reasons=["dynamic-import"])


def test_scoped_fixture_reads_belong_to_every_user_of_the_fixture(traced):
    base = {"conftest.py", "c20/conftest.py", "c20/test_c20.py"}
    assert_record(traced, "c20/test_c20.py::test_first", base | {"c20/c20.txt"})
    assert_record(traced, "c20/test_c20.py::test_second", base | {"c20/c20.txt"})
    assert_record(traced, "c20/test_c20.py::test_third", base)


def test_a_file_the_test_wrote_before_reading_is_not_a_dependency(traced):
    assert_record(traced, "test_c21_write.py::test_it", {"conftest.py", "test_c21_write.py"})


def test_a_read_at_test_module_import_belongs_to_the_modules_tests(traced):
    assert_record(traced, "test_p1_modread.py::test_it", {"conftest.py", "test_p1_modread.py", "p1data/value.txt"})


def test_data_that_parametrizes_a_test_is_a_dependency_of_its_cases(traced):
    for case in (1, 2):
        assert_record(traced, f"test_p1_param.py::test_it[{case}]",
                      {"conftest.py", "test_p1_param.py", "p1data/cases.json"})


def test_a_module_loaded_by_path_at_import_time_carries_its_reads(traced):
    assert_record(traced, "test_p2_loaded.py::test_it", {"conftest.py", "test_p2_loaded.py", "p2_loaded.py", "p2_loaded.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_listing_made_by_a_module_while_it_is_imported_is_recorded(traced, name):
    assert_record(traced, f"test_p3_lazy.py::{name}", {"conftest.py", "test_p3_lazy.py", "p3_reg.py"},
                  listings={"p3_plugins": sha(b"a.txt")})


def test_an_import_that_found_nothing_records_every_candidate_as_absent(traced):
    probes = traced["records"]["test_p4_optional.py::test_it"]["probes"]
    for candidate in ("p4_opt/__init__.py", "p4_opt.py", "p4_opt"):
        assert probes[candidate] == "absent", candidate


def test_an_import_resolved_after_a_miss_records_the_earlier_candidates(traced):
    record = traced["records"]["p4s/test_p4_shadow.py::test_it"]
    assert "p4s/p4_shadow.py" in record["files"]
    assert record["probes"]["p4_shadow.py"] == "absent"
    assert record["probes"]["p4s/p4_shadow/__init__.py"] == "absent"


def test_isolated_python_child_forces_rerun(traced):
    assert_record(traced, "test_p5_isolated.py::test_it", {"conftest.py", "test_p5_isolated.py"}, reasons=["child-env-dropped"])


def test_an_unrelated_child_log_does_not_stand_in_for_a_missing_one(traced):
    assert_record(traced, "test_p5_log_identity.py::test_it", {"conftest.py", "test_p5_log_identity.py"},
                  reasons=["child-log-missing"])


def test_multiprocessing_spawn_forces_rerun(traced):
    record = traced["records"]["test_p6_spawn.py::test_it"]
    assert record["always_rerun"] == ["mp-spawn"]
    assert "p6_worker.py" in record["files"]


def test_repository_path_passed_to_a_child_only_through_its_environment_forces_rerun(traced):
    assert_record(traced, "test_p7_env_child.py::test_it", {"conftest.py", "test_p7_env_child.py"},
                  reasons=["non-python-subprocess"])


def test_a_file_whose_name_contains_an_ignored_directory_name_is_recorded(traced):
    assert_record(traced, "test_p8_name.py::test_it",
                  {"conftest.py", "test_p8_name.py", "data/my__pycache__notes.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_scoped_fixture_requested_by_getfixturevalue_belongs_to_its_users(traced, name):
    assert_record(traced, f"p9/test_p9.py::{name}", {"conftest.py", "p9/conftest.py", "p9/test_p9.py", "p9/p9.txt"})


@pytest.mark.parametrize("nodeid", [
    "test_q1_cache.py::test_first", "test_q1_cache.py::test_second", "test_q1b_cache.py::test_other_file"])
def test_a_value_cached_during_an_earlier_test_still_carries_its_data_file(traced, nodeid):
    assert_record(traced, nodeid, {"conftest.py", nodeid.split("::")[0], "q1_cache.py", "q1data/table.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_module_loaded_by_path_and_kept_by_a_cached_loader_carries_its_reads(traced, name):
    assert_record(traced, f"test_q2_loader.py::{name}", {
        "conftest.py", "test_q2_loader.py", "q2_loader.py", "q2_loaded.py", "q2_loaded.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_module_loaded_by_path_from_a_module_body_keeps_its_link_for_later_tests(traced, name):
    assert_record(traced, f"test_s1_loader.py::{name}", {
        "conftest.py", "test_s1_loader.py", "s1_loader.py", "s1_mid.py", "s1_inner.py", "s1_inner.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_conftest_fixture_reaches_every_test_using_it(traced, name):
    assert_record(traced, f"s2/test_s2.py::{name}", {
        "conftest.py", "s2/conftest.py", "s2/test_s2.py", "s2/s2data.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_fixture_of_the_test_module_reaches_every_test_using_it(traced, name):
    assert_record(traced, f"test_s3_module_fixture.py::{name}", {
        "conftest.py", "test_s3_module_fixture.py", "s3data.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_decorator_in_another_file_reaches_every_decorated_test(traced, name):
    assert_record(traced, f"test_s4_decorated.py::{name}", {
        "conftest.py", "test_s4_decorated.py", "deco.py", "deco.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_decorator_in_the_test_file_reaches_every_decorated_test(traced, name):
    assert_record(traced, f"test_s6_infile_deco.py::{name}", {
        "conftest.py", "test_s6_infile_deco.py", "ind.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_bare_decorator_in_another_file_reaches_every_decorated_test(traced, name):
    assert_record(traced, f"test_s7_bare_deco_other_file.py::{name}", {
        "conftest.py", "test_s7_bare_deco_other_file.py", "bare_deco.py", "bare.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_bare_decorator_in_the_test_file_reaches_every_decorated_test(traced, name):
    assert_record(traced, f"test_s8_bare_deco_in_file.py::{name}", {
        "conftest.py", "test_s8_bare_deco_in_file.py", "bare_in.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_test_bodys_direct_read_reaches_every_test_of_its_file(traced, name):
    assert_record(traced, f"test_s9_own_read.py::{name}", {
        "conftest.py", "test_s9_own_read.py", "own.txt"})


@pytest.mark.parametrize("name", ["test_first", "test_second"])
def test_a_read_cached_by_a_module_fixture_reaches_every_method_of_a_test_class(traced, name):
    assert_record(traced, f"test_s5_class.py::TestS5::{name}", {
        "conftest.py", "test_s5_class.py", "s5data.txt"})


def test_a_stub_found_on_path_inside_the_repository_forces_rerun(traced):
    assert_record(traced, "test_q3_path_stub.py::test_popen", {"conftest.py", "test_q3_path_stub.py"},
                  reasons=["non-python-subprocess"])


def test_os_system_resolving_a_stub_on_path_inside_the_repository_forces_rerun(traced):
    assert_record(traced, "test_q3_path_stub.py::test_system", {"conftest.py", "test_q3_path_stub.py"},
                  reasons=["untraced-exec"])


def test_a_child_that_lost_its_own_child_is_flagged_though_no_chain_links_it_to_the_test(traced):
    assert_record(traced, "test_q4_unlinked_parent.py::test_it", {"conftest.py", "test_q4_unlinked_parent.py"},
                  reasons=["child-log-missing"])


BOOM = {
    "conftest.py": (
        "import pytest\n\nimport dep_tracer\n\n"
        "_closure = dep_tracer.import_closure\n_activate = dep_tracer.activate\n_armed = {'begin': False, 'end': False}\n\n\n"
        "def _boom_closure(*args, **kwargs):\n"
        "    if _armed['end']:\n        raise RuntimeError('boom')\n    return _closure(*args, **kwargs)\n\n\n"
        "def _boom_activate(cur):\n"
        "    if _armed['begin'] and cur is not None:\n        _armed['begin'] = False\n        raise RuntimeError('boom')\n"
        "    return _activate(cur)\n\n\n"
        "dep_tracer.import_closure = _boom_closure\ndep_tracer.activate = _boom_activate\n\n\n"
        "@pytest.hookimpl(tryfirst=True, wrapper=True)\n"
        "def pytest_runtest_protocol(item, nextitem):\n"
        "    _armed['begin'] = item.name == 'test_boom_begin'\n    _armed['end'] = item.name == 'test_boom_end'\n"
        "    return (yield)\n"
    ),
    "test_boom.py": (
        "import os\n\n\n"
        "def test_boom_begin():\n    assert 'dep_tracer_site' not in os.environ.get('PYTHONPATH', '')\n\n\n"
        "def test_boom_end():\n    pass\n\n\n"
        "def test_plain():\n    assert 'dep_tracer_site' in os.environ.get('PYTHONPATH', '')\n"
    ),
}


def test_a_tracer_failure_is_a_rerun_record_not_an_internal_error(tmp_path):
    root = _make_repo((tmp_path / "repo").resolve(), BOOM)
    record_dir = tmp_path / "records"
    run = _pytest(root, record_dir, ".")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    assert "INTERNALERROR" not in run.stdout + run.stderr
    records = dep_tracer.load_records(record_dir)
    assert records["test_boom.py::test_boom_begin"]["always_rerun"] == ["tracer-error"]
    assert records["test_boom.py::test_boom_end"] == {"files": {}, "listings": {}, "probes": {}, "always_rerun": ["tracer-error"]}
    assert records["test_boom.py::test_plain"]["always_rerun"] == []
    assert "test_boom.py" in records["test_boom.py::test_plain"]["files"]


OWNER_LOOKUP_FAILS_IN_A_TEST = {
    "test_owner.py": (
        "import dep_tracer\n\n\ndef _fail(*args, **kwargs):\n    raise RuntimeError('boom')\n\n\n"
        "def test_it():\n    real = dep_tracer._owners\n    dep_tracer._owners = _fail\n"
        "    try:\n        open(__file__).read()\n    finally:\n        dep_tracer._owners = real\n"
    ),
}

OWNER_LOOKUP_FAILS_OUTSIDE_A_TEST = {
    "conftest.py": (
        "import os\n\nimport dep_tracer\n\n\ndef _fail(*args, **kwargs):\n    raise RuntimeError('boom')\n\n\n"
        "def pytest_collection_modifyitems(config, items):\n"
        "    real = dep_tracer._owners\n    dep_tracer._owners = _fail\n"
        "    try:\n        os.stat(__file__)\n    finally:\n        dep_tracer._owners = real\n"
    ),
    "test_plain.py": "def test_it():\n    pass\n",
}


@pytest.mark.parametrize("files, nodeid", [
    (OWNER_LOOKUP_FAILS_IN_A_TEST, "test_owner.py::test_it"),
    (OWNER_LOOKUP_FAILS_OUTSIDE_A_TEST, "test_plain.py::test_it"),
])
def test_a_failed_owner_lookup_is_a_rerun_record_not_a_silent_drop(tmp_path, files, nodeid):
    root = _make_repo((tmp_path / "repo").resolve(), files)
    run = _pytest(root, tmp_path / "records", ".")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    assert dep_tracer.load_records(tmp_path / "records")[nodeid]["always_rerun"] == ["tracer-error"]


def test_tracer_off_by_default(tmp_path):
    root = _make_repo((tmp_path / "repo").resolve(), {"test_x.py": "def test_it():\n    pass\n"})
    record_dir = tmp_path / "records"
    run = _pytest(root, record_dir, ".", enabled=False)
    assert run.returncode == 0, run.stdout
    assert not record_dir.exists() or not list(record_dir.iterdir())


def test_per_worker_files_under_xdist(tmp_path):
    pytest.importorskip("xdist")
    tests = {f"test_w{i}.py": "def test_it():\n    pass\n" for i in range(4)}
    root = _make_repo((tmp_path / "repo").resolve(), tests)
    record_dir = tmp_path / "records"
    run = _pytest(root, record_dir, "-n", "2", ".")
    assert run.returncode == 0, run.stdout
    names = sorted(p.name for p in record_dir.glob("*.jsonl"))
    assert names and all(n.startswith("gw") for n in names)
    assert sorted(dep_tracer.load_records(record_dir)) == [f"test_w{i}.py::test_it" for i in range(4)]


def test_outcomes_equal_with_and_without_tracer(tmp_path):
    outcomes = {}
    for enabled in (False, True):
        report = tmp_path / f"report-{enabled}.xml"
        record_dir = tmp_path / f"records-{enabled}"
        env = _env(record_dir, REPO, enabled)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--rootdir", str(REPO),
             f"--junitxml={report}", *OUTCOME_SAMPLE],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, run.stdout[-3000:]
        cases = ET.parse(report).getroot().iter("testcase")
        outcomes[enabled] = {f"{c.get('classname')}.{c.get('name')}": [child.tag for child in c] for c in cases}
    assert len(set(OUTCOME_SAMPLE)) == 50
    assert len(outcomes[True]) == len(OUTCOME_SAMPLE)
    assert outcomes[True] == outcomes[False]
    assert sorted(dep_tracer.load_records(tmp_path / "records-True")) == sorted(OUTCOME_SAMPLE)


def test_requires_python_312():
    assert sys.version_info >= (3, 12), "dep_tracer needs Python 3.12 (sys.monitoring)"


def test_the_tool_id_is_not_one_that_cpython_tools_claim():
    monitoring = sys.monitoring
    assert dep_tracer.TOOL_ID not in (
        monitoring.DEBUGGER_ID, monitoring.COVERAGE_ID, monitoring.PROFILER_ID, monitoring.OPTIMIZER_ID)


def test_without_sys_monitoring_the_tracer_is_unavailable_not_broken(monkeypatch):
    monkeypatch.delattr(sys, "monitoring")
    assert dep_tracer._start_monitoring() is False


def test_a_taken_monitoring_tool_id_makes_the_tracer_unavailable(monkeypatch):
    sys.monitoring.use_tool_id(5, "occupied")
    try:
        monkeypatch.setattr(dep_tracer, "TOOL_ID", 5)
        assert dep_tracer._start_monitoring() is False
    finally:
        sys.monitoring.free_tool_id(5)


def test_docstring_documents_record_format():
    doc = dep_tracer.__doc__
    assert dep_tracer.ENABLE_ENV in doc
    assert "<repo>/.pytest_cache/core-dep-tracer" in doc and dep_tracer.DIR_ENV in doc
    for code in dep_tracer.REASON_CODES:
        assert f"``{code}``" in doc or code in doc, code
    for token in ("listings", "probes", "always_rerun", "listing_digest", "probe_digest", "file_digest", "gw0.jsonl"):
        assert token in doc, token


def test_digests_of_file_listing_and_probe(tmp_path):
    (tmp_path / "f.txt").write_bytes(b"abc")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "g.txt").write_text("g")
    assert dep_tracer.file_digest(str(tmp_path / "f.txt")) == fsha(tmp_path / "f.txt")
    assert dep_tracer.file_digest(str(tmp_path / "none")) == "absent"
    assert dep_tracer.file_digest(str(tmp_path)) == "dir"
    assert dep_tracer.listing_digest(str(tmp_path)) == sha(b"f.txt\ng.txt")
    assert dep_tracer.listing_digest(str(tmp_path / "none")) == "absent"
    assert dep_tracer.probe_digest(str(tmp_path)) == "dir"
    (tmp_path / "ln").symlink_to("f.txt")
    assert dep_tracer.probe_digest(str(tmp_path / "ln"), follow=False) == "symlink:f.txt"
    assert dep_tracer.probe_digest(str(tmp_path / "ln")) == fsha(tmp_path / "f.txt")


def test_a_chmod_alone_changes_the_file_and_probe_digests(tmp_path):
    target = tmp_path / "hook"
    target.write_bytes(b"#!/bin/sh\n")
    target.chmod(0o755)
    before_file, before_probe = dep_tracer.file_digest(str(target)), dep_tracer.probe_digest(str(target))
    target.chmod(0o644)
    assert dep_tracer.file_digest(str(target)) != before_file
    assert dep_tracer.probe_digest(str(target)) != before_probe
    target.chmod(0o755)
    assert dep_tracer.file_digest(str(target)) == before_file


def test_import_closure_follows_relative_function_level_and_literal_dynamic_imports(tmp_path):
    _make_repo(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from . import b\nfrom .c import X\n\n\ndef f():\n    import d\n",
        "pkg/b.py": "",
        "pkg/c.py": "X = 1\n",
        "d.py": "import importlib\nimportlib.import_module('lit')\n",
        "lit.py": "",
        "other.py": "",
    })
    files, reasons, _ = dep_tracer.import_closure([str(tmp_path / "pkg/a.py")], search=(str(tmp_path),))
    assert {Path(f).relative_to(tmp_path).as_posix() for f in files} == {
        "pkg/a.py", "pkg/__init__.py", "pkg/b.py", "pkg/c.py", "d.py", "lit.py"}
    assert reasons == set()


def test_import_closure_flags_computed_names_and_unparsable_files(tmp_path):
    _make_repo(tmp_path, {"a.py": "__import__(name)\n", "bad.py": "def (:\n"})
    _, reasons, _ = dep_tracer.import_closure(
        [str(tmp_path / "a.py"), str(tmp_path / "bad.py")], search=(str(tmp_path),))
    assert reasons == {"dynamic-import", "unanalysable-source"}


@pytest.mark.parametrize("source", [
    "from importlib import import_module as imp\nimp(name)\n",
    "import importlib as il\nil.import_module(name)\n",
    "import importlib\ngetattr(importlib, attr)(name)\n",
    "import importlib.util\nimportlib.util.find_spec(name)\n",
    "from importlib.util import find_spec as fs\nfs(name)\n",
    "import importlib\nloader = importlib.import_module\n",
    "import builtins\ngetattr(builtins, '__import__')('x')\n",
], ids=["aliased-function", "aliased-module", "getattr", "find-spec", "aliased-find-spec", "reference", "builtins-getattr"])
def test_import_closure_flags_aliased_and_attribute_access_dynamic_imports(tmp_path, source):
    _make_repo(tmp_path, {"a.py": source})
    _, reasons, _ = dep_tracer.import_closure([str(tmp_path / "a.py")], search=(str(tmp_path),))
    assert reasons == {"dynamic-import"}


def test_import_closure_follows_an_aliased_literal_import_and_ignores_unrelated_find_spec_and_getattr(tmp_path):
    _make_repo(tmp_path, {
        "a.py": (
            "from importlib import import_module as imp\nimport importlib\n\nimp('lit')\n"
            "importlib.util.find_spec('lit2')\ngetattr(importlib, 'util')\n\n\n"
            "class Finder:\n    def find_spec(self, name):\n        return name\n\n\nFinder().find_spec(object)\n"
            "getattr(Finder, 'find_spec')\n"
        ),
        "lit.py": "", "lit2.py": "",
    })
    files, reasons, _ = dep_tracer.import_closure([str(tmp_path / "a.py")], search=(str(tmp_path),))
    assert {Path(f).name for f in files} == {"a.py", "lit.py", "lit2.py"}
    assert reasons == set()


def test_import_closure_reports_missed_candidates_but_not_standard_library_names(tmp_path):
    _make_repo(tmp_path, {"a.py": "import os\nimport nowhere\n"})
    _, _, probed = dep_tracer.import_closure([str(tmp_path / "a.py")], search=(str(tmp_path),))
    assert {Path(p).relative_to(tmp_path).as_posix() for p in probed} == {"nowhere/__init__.py", "nowhere.py", "nowhere"}


def test_import_closure_follows_the_extra_edges_it_is_given(tmp_path):
    _make_repo(tmp_path, {"a.py": "", "loaded.py": ""})
    a, loaded = str(tmp_path / "a.py"), str(tmp_path / "loaded.py")
    files, _, _ = dep_tracer.import_closure([a], search=(str(tmp_path),), extra=lambda p: [loaded] if p == a else [])
    assert files == {a, loaded}


def test_load_records_rejects_an_unknown_line_kind(tmp_path):
    (tmp_path / "main.jsonl").write_text('{"kind": "bogus"}\n')
    with pytest.raises(ValueError, match="unknown record kind"):
        dep_tracer.load_records(tmp_path)


def test_load_records_want_keeps_only_the_named_tests_and_matches_a_whole_load(tmp_path):
    (tmp_path / "main.jsonl").write_text(
        '{"kind": "file", "id": 0, "path": "a.py", "digest": "sha256:aa"}\n'
        '{"kind": "file", "id": 1, "path": "b.py", "digest": "sha256:bb"}\n'
        '{"kind": "test", "id": "t::one", "files": [0], "listings": {}, "probes": {}, "always_rerun": []}\n'
        '{"kind": "test", "id": "t::two", "files": [1], "listings": {}, "probes": {}, "always_rerun": []}\n')
    whole = dep_tracer.load_records(tmp_path)
    assert dep_tracer.load_records(tmp_path, want=["t::one"]) == {"t::one": whole["t::one"]}
    assert dep_tracer.load_records(tmp_path, want=["t::missing"]) == {}


def test_load_records_keeps_the_last_line_of_a_test_seen_twice_wanted_or_not(tmp_path):
    (tmp_path / "main.jsonl").write_text(
        '{"kind": "file", "id": 0, "path": "a.py", "digest": "sha256:aa"}\n'
        '{"kind": "test", "id": "t::one", "files": [0], "listings": {}, "probes": {}, "always_rerun": []}\n'
        '{"kind": "test", "id": "t::one", "files": [], "listings": {}, "probes": {}, "always_rerun": ["git-repo"]}\n')
    last = {"files": {}, "listings": {}, "probes": {}, "always_rerun": ["git-repo"]}
    assert dep_tracer.load_records(tmp_path)["t::one"] == last
    assert dep_tracer.load_records(tmp_path, want=["t::one"])["t::one"] == last


def test_load_records_rejects_an_unknown_line_kind_even_when_want_names_other_tests(tmp_path):
    (tmp_path / "main.jsonl").write_text(
        '{"kind": "test", "id": "t::one", "files": [], "listings": {}, "probes": {}, "always_rerun": []}\n'
        '{"kind": "bogus"}\n')
    with pytest.raises(ValueError, match="unknown record kind"):
        dep_tracer.load_records(tmp_path, want=["t::one"])


SESSION_HOOK_GIT = (
    "import subprocess\n\n\n"
    "def pytest_collection_modifyitems(config, items):\n"
    "    subprocess.run(['git', '--version'], capture_output=True)\n"
)
SESSION_HOOK_GIT_UNTRACED = (
    "import subprocess\n\nimport dep_tracer\n\n\n"
    "def pytest_collection_modifyitems(config, items):\n"
    "    with dep_tracer.untraced():\n"
    "        subprocess.run(['git', '--version'], capture_output=True)\n"
)


@pytest.mark.parametrize(("conftest", "reasons"), [(SESSION_HOOK_GIT, ["git-repo"]), (SESSION_HOOK_GIT_UNTRACED, [])],
                         ids=["traced", "untraced"])
def test_a_session_hook_git_call_reaches_every_test_unless_it_runs_untraced(tmp_path, conftest, reasons):
    root = _make_repo((tmp_path / "repo").resolve(), {"conftest.py": conftest, "test_x.py": "def test_it():\n    pass\n"})
    run = _pytest(root, tmp_path / "records", ".")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    assert dep_tracer.load_records(tmp_path / "records")["test_x.py::test_it"]["always_rerun"] == reasons


READS_GIT_FILES = (
    "from pathlib import Path\n\n\n"
    "def test_it():\n"
    "    for name in ('index', 'HEAD'):\n"
    "        (Path(__file__).parent / '.git' / name).read_bytes()\n"
)


def test_the_git_index_is_no_dependency_but_other_git_files_are(tmp_path):
    root = _make_repo((tmp_path / "repo").resolve(),
                      {".git/index": "x", ".git/HEAD": "ref: main\n", "test_x.py": READS_GIT_FILES})
    run = _pytest(root, tmp_path / "records", "test_x.py")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    files = dep_tracer.load_records(tmp_path / "records")["test_x.py::test_it"]["files"]
    assert ".git/HEAD" in files and ".git/index" not in files
