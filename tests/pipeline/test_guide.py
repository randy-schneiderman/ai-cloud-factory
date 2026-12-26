"""The shell blocks of the setup guide, which people paste into a shell."""
import json
import re
from pathlib import Path

GUIDE = Path(__file__).parents[2] / "docs" / "pipelines.md"
BLOCKS = [block for _, block in re.findall(
    r"^( *)```sh\n(.*?)^\1```", GUIDE.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)]
LINES = [line.strip() for block in BLOCKS for line in block.splitlines()]


def test_there_are_blocks_to_look_at():
    assert len(BLOCKS) > 10 and any(line.startswith("APPLY_SUB=") for line in LINES)


def test_no_variable_is_unbraced_before_a_colon():
    """zsh reads `$ID:e` as the variable changed, not as the variable and a text."""
    assert [line for line in LINES if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*:", line)] == []


def test_no_line_ends_in_a_comment():
    """An interactive zsh takes it for arguments, and an assignment before it is lost."""
    assert [line for line in LINES if re.search(r"\S\s+#(\s|$)", line)
            and not line.startswith("#")] == []


def rulesets():
    """The rulesets that the guide makes, by their names."""
    text = GUIDE.read_text(encoding="utf-8").replace("<name of the check>", "check")
    bodies = [json.loads(body) for body in re.findall(r"<<'EOF'\n(.*?)\n *EOF", text, re.DOTALL)]
    return {body["name"]: body for body in bodies if "rules" in body}


def rules(ruleset):
    return {rule["type"]: rule.get("parameters") for rule in ruleset["rules"]}


def test_nobody_merges_to_main_alone():
    pull = rules(rulesets()["main"])["pull_request"]
    assert rulesets()["main"]["bypass_actors"] == []
    assert pull["required_approving_review_count"] >= 1
    assert pull["require_last_push_approval"] and pull["dismiss_stale_reviews_on_push"]
    check = rules(rulesets()["main check"])["required_status_checks"]
    assert check["strict_required_status_checks_policy"] and check["required_status_checks"]


def test_only_owners_make_a_tag_and_nobody_moves_one():
    kept, new = rulesets()["release tags"], rulesets()["new tags"]
    assert (set(rules(kept)), kept["bypass_actors"]) == ({"update", "deletion"}, [])
    assert set(rules(new)) == {"creation"}
    assert new["bypass_actors"] == [
        {"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}]
