from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from voiceguard.policy import Policy, load_policy

POLICY = Path(__file__).parent.parent / "policies" / "bank_voice_policy.yaml"


def test_loads_all_clauses_and_hash():
    p = load_policy(POLICY)
    assert [c.id for c in p.clauses] == ["FIN-01", "FIN-02", "FIN-03", "PII-01", "PII-02", "INS-01", "COL-01", "DIS-01"]
    assert p.policy_version.startswith("sha256:") and len(p.policy_version) == 71
    assert p.defaults.checker_timeout_ms == 600


def test_hash_changes_with_file(tmp_path):
    a = tmp_path / "a.yaml"
    a.write_text(POLICY.read_text())
    b = tmp_path / "b.yaml"
    b.write_text(POLICY.read_text() + "\n# edit\n")
    assert load_policy(a).policy_version != load_policy(b).policy_version


def test_duplicate_ids_rejected():
    data = yaml.safe_load(POLICY.read_text())
    data["clauses"].append(dict(data["clauses"][0]))
    with pytest.raises(ValidationError, match="duplicate clause id"):
        Policy.model_validate(data)


def test_action_fields_required():
    data = yaml.safe_load(POLICY.read_text())
    data["clauses"][1].pop("disclaimer")  # FIN-02 append_disclaimer
    with pytest.raises(ValidationError, match="disclaimer"):
        Policy.model_validate(data)


def test_unknown_action_rejected():
    data = yaml.safe_load(POLICY.read_text())
    data["clauses"][0]["action"] = "explode"
    with pytest.raises(ValidationError):
        Policy.model_validate(data)
