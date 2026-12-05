"""Synthetic G03 tests. No real speakers, reviewers, transcripts or confirmation data."""
from argparse import Namespace
from datetime import datetime
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

import pv_next_confirmation_blind as blind
from pv_next_decisions import decide
from pv_next_eval import RULES, validate_manifest
from test_pv_next_eval import row, sha


class ConfirmationBlindTest(unittest.TestCase):
    def test_frozen_end_to_end_and_refusal_cases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def put(name, value):
                path = root / name
                path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                return path

            def receipt(path):
                return {"path": path.relative_to(root).as_posix(), "sha256": blind.digest(path)}

            def jsonl(name, data):
                path = root / name
                path.write_text("".join(json.dumps(entry) + "\n" for entry in data), encoding="utf-8")
                return path

            config = Path(__file__).parent / "configs/gates.json"
            policy = json.loads(config.read_text(encoding="utf-8"))
            policy["status"] = "frozen"
            gates = put("gates.json", policy)
            data = []
            for i in range(1000):
                uid = f"fixture-{i}"
                audio = root / f"{uid}.wav"
                with wave.open(str(audio), "wb") as clip:
                    clip.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    clip.writeframes(struct.pack("<h", i) * 80)
                data.append(row(uid, "confirmation", research_role="D-core", end_sample=80,
                                duration_ms=5, audio_path=audio.name, audio_sha256=blind.digest(audio),
                                language_tags=[["zh"], ["en"], ["zh", "en"]][i % 3]))
            _, split_hash = validate_manifest(data)
            strata = {item["utterance_id"]: "normal" if i < 800 else "difficult"
                      for i, item in enumerate(data)}
            rights = dict(scope="D-core blind review", custodian_id="synthetic-custodian",
                          authorized_at="2025-12-31T00:00:00Z",
                          allowed_audio_sha256=[item["audio_sha256"] for item in data])
            prereg = dict(schema_version=1, scope="D-core", gates_sha256=receipt(gates)["sha256"],
                          frozen_at="2026-01-01T00:00:00Z", split_hash=split_hash, normalization=RULES,
                          g03=dict(method=blind.METHOD, seed=47, strata=receipt(put("strata.json", strata)),
                                   rights=receipt(put("rights.json", rights))))
            evidence = dict(schema_version=1, scope="D-core", manifest=receipt(jsonl("manifest.jsonl", data)))
            for arm, arm_id in (("baseline", "B0"), ("candidate", "C1")):
                binding = dict(id=arm_id, configuration_sha256=sha(arm_id))
                prereg[arm] = binding
                publications = [dict(utterance_id=item["utterance_id"], audio_sha256=item["audio_sha256"],
                                     outcome="published", published_text=arm_id + item["utterance_id"])
                                for item in data]
                if arm == "candidate":
                    publications[0].update(outcome="not_published", published_text="")
                evidence[arm] = dict(**binding, kind="measured", run_id=arm_id + "-fixture",
                                     started_at="2026-01-02T00:00:00Z", completed_at="2026-01-02T01:00:00Z",
                                     publication_source="observed_display",
                                     final_publication=receipt(jsonl(f"{arm}.jsonl", publications)))
            evidence["preregistration"] = receipt(put("prereg.json", prereg))
            evidence_file = put("evidence.json", evidence)
            packet = root / "packet"
            args = Namespace(gates=gates, evidence=evidence_file, out=packet)
            with self.assertRaisesRegex(ValueError, "requires frozen"):
                blind.prepare_confirmation(Namespace(gates=config, evidence=evidence_file, out=packet))
            self.assertFalse(packet.exists())
            with patch.object(blind, "datetime") as clock:
                clock.now.return_value = datetime.fromisoformat("2026-01-03T00:00:00+00:00")
                blind.prepare_confirmation(args)

            first = json.loads((packet / "review_a/items.json").read_text(encoding="utf-8"))
            second = json.loads((packet / "review_b/items.json").read_text(encoding="utf-8"))
            self.assertTrue({item["item_id"] for item in first}.isdisjoint(item["item_id"] for item in second))
            self.assertEqual(len({item["audio"] for item in first}), 2000)
            review_meta = dict(operator_key=receipt(packet / "operator-key.json"), reviewers={})
            for name, items in zip(blind.REVIEWERS, (first, second), strict=True):
                votes = [dict(item_id=item["item_id"], usable=None if not item["text"] else
                              not (name == "review_b" and item["text"] == "C1fixture-1")) for item in items]
                seal = dict(kind="independent_human", reviewer_id=f"synthetic-{name}", languages=["zh", "en"],
                            sealed_at="2026-01-04T00:00:00Z", ratings=receipt(put(name + "-ratings.json", votes)))
                review_meta["reviewers"][name] = receipt(put(name + "-seal.json", seal))
            evidence["blind_review"] = review_meta
            put("evidence.json", evidence)
            arbitration = root / "adjudication"
            with patch.object(blind, "datetime") as clock:
                clock.now.return_value = datetime.fromisoformat("2026-01-05T00:00:00+00:00")
                blind.prepare_arbitration(Namespace(gates=gates, evidence=evidence_file, out=arbitration))
            shown = json.loads((arbitration / "arbiter/items.json").read_text(encoding="utf-8"))
            self.assertEqual([item["text"] for item in shown], ["C1fixture-1"])
            self.assertTrue({item["item_id"] for item in shown}.isdisjoint(item["item_id"] for item in first + second))

            def gate(trust=None):
                report = decide(gates, put("evidence.json", evidence), trusted_signers=trust)
                self.assertIsNone(report["release_claim"])
                return next(result for result in report["gates"] if result["id"] == "G03")

            review_meta["unblinded_at"] = "2026-01-07T00:00:00Z"
            self.assertEqual(gate()["status"], "undetermined")
            review_meta.update(arbitration_key=receipt(arbitration / "arbitration-key.json"),
                               arbitration=receipt(put("arbiter-seal.json", dict(
                                   kind="independent_human", reviewer_id="synthetic-arbiter", languages=["zh", "en"],
                                   sealed_at="2026-01-06T00:00:00Z",
                                   ratings=receipt(put("arbiter-ratings.json", [
                                       dict(item_id=shown[0]["item_id"], usable=True)]))))))
            unsealed = gate()
            self.assertEqual(unsealed["status"], "undetermined", unsealed)
            self.assertIn("trust anchor", unsealed["missing"][0])
            statement = root / "custody-statement.json"
            blind.prepare_custody_statement(Namespace(gates=gates, evidence=evidence_file, out=statement))
            key = root / "synthetic-ed25519"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "pocketvoice-g03", "-f", str(key), str(statement)],
                           check=True, capture_output=True)
            allowed = root / "allowed-signers"
            public_key = (root / "synthetic-ed25519.pub").read_text(encoding="utf-8")
            allowed.write_text("synthetic-custodian " + public_key, encoding="utf-8")
            review_meta["custody_seal"] = {
                "statement": receipt(statement), "signature": receipt(root / "custody-statement.json.sig")
            }
            decision = gate(allowed)
            self.assertEqual(decision["status"], "pass", decision)
            self.assertTrue(decision["measurement"]["custody_seal_verified"])
            self.assertNotIn("custody_statement", decision)
            normal = decision["measurement"]["arms"]["candidate"]["normal"]
            self.assertEqual((normal["usable"], normal["total"]), (799, 800))
            self.assertLess(decision["measurement"]["arms"]["candidate"]["difficult"]["interval"][0], 1)
            self.assertEqual(decision["measurement"]["missing_initial"], 0)
            allowed.write_text("wrong-custodian " + public_key, encoding="utf-8")
            self.assertIn("Untrusted or invalid", gate(allowed)["missing"][0])

            review_meta["unblinded_at"] = "2026-01-03T12:00:00Z"
            self.assertIn("before unblinding", gate()["missing"][0])
            review_meta["unblinded_at"] = "2026-01-07T00:00:00Z"
            review_meta["reviewers"]["review_b"] = review_meta["reviewers"]["review_a"]
            self.assertIn("exactly the assigned items", gate()["missing"][0])
            review_meta["reviewers"]["review_b"] = receipt(root / "review_b-seal.json")
            evidence["candidate"]["publication_source"] = "engine_output"
            self.assertIn("displayed text capture", gate()["missing"][0])
            evidence["candidate"]["publication_source"] = "observed_display"
            (packet / "review_b" / second[0]["audio"]).write_bytes(b"tampered")
            self.assertIn("SHA-256 mismatch", gate()["missing"][0])


if __name__ == "__main__":
    unittest.main()
