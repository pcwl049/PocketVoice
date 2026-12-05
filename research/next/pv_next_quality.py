"""Export the G02 statement for independent custody review and signing."""

import argparse
from pathlib import Path

from pv_next_confirmation_blind import statement_bytes
from pv_next_decisions import quality, read_json
from pv_next_eval import require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gates", "evidence", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    try:
        policy, policy_sha = read_json(args.gates)
        result = dict(trace={"gates_sha256": policy_sha}, missing=[])
        evidence, _ = read_json(args.evidence)
        versions = (policy.get("schema_version"), evidence.get("schema_version"))
        require(all(type(version) is int and version == 1 for version in versions) and policy["status"] == "frozen",
                "Expected v1 evidence and a frozen gate policy")
        gate, = [row for row in policy["gates"] if row["id"] == "G02"]
        require(gate["metric"] == "candidate minus B0 MER" and gate["decision_statistic"] == "upper confidence bound",
                "Unsupported G02 metric domain or interval direction")
        quality(gate, policy, policy_sha, evidence, args.evidence.resolve().parent, result, include_custody_statement=True)
        require("custody_statement" in result, ", ".join(result["missing"]))
    except (KeyError, OSError, OverflowError, TypeError, ValueError) as error:
        parser.exit(1, f"G02 custody evidence incomplete: {error}\n")
    with args.out.open("xb") as stream:
        stream.write(statement_bytes(result["custody_statement"]))


if __name__ == "__main__":
    main()
