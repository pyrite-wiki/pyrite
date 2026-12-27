"""QA cannot judge an indexed entry by a rubric its KB can no longer supply (#1606)."""

import pytest

from tests.test_a_kb_yaml_answers_the_same_everywhere import _make, _two_kbs
from tests.test_a_kb_yaml_that_does_not_load import ENTRY, _json_doc


@pytest.mark.parametrize("kind", ["duplicate-key", "link-to-good", "socket"])
@pytest.mark.parametrize(
    "scope",
    [
        "kb",
        "all",
        pytest.param(
            "entry",
            marks=pytest.mark.control(reason="Single-entry QA already checks kb.yaml first."),
        ),
    ],
)
def test_qa_skips_only_the_refused_kbs_rubric(tmp_path, kind, scope):
    world, _, bad = _two_kbs(tmp_path)
    args = {"kb": ["bad"], "all": [], "entry": ["bad", "--entry", "x"]}[scope]

    def validate():
        result = world.cli("qa", "validate", *args, "--format", "json")
        return [(i["kb_name"], i["rule"], i.get("field")) for i in _json_doc(result)["issues"]]

    try:
        (bad / "x.md").write_text(ENTRY.replace("title: X", "title: Untitled"), encoding="utf-8")
        world.index()
        before = validate()
        assert ("bad", "rubric_violation", "title") in before

        _make(kind, bad)
        after = validate()
        assert after.count(("bad", "kb_unreadable", "path")) == 1
        assert not any(kb == "bad" and rule == "rubric_violation" for kb, rule, _ in after)
        if scope != "entry":
            assert ("bad", "orphan_entry", None) in after
        if scope == "all":
            assert [i for i in after if i[0] == "good"] == [i for i in before if i[0] == "good"]
    finally:
        world.close()
