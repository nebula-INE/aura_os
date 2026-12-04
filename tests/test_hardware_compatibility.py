from __future__ import annotations

import copy
import importlib.util
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = ROOT / "hardware" / "compatibility-matrix.json"
VALIDATOR_PATH = ROOT / "scripts" / "validate-hardware-compatibility.py"

_spec = importlib.util.spec_from_file_location("aura_hardware_matrix_validator", VALIDATOR_PATH)
if _spec is None or _spec.loader is None:
    raise ImportError(f"cannot load hardware matrix validator at {VALIDATOR_PATH}")
_validator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_validator)
validate_matrix = _validator.validate_matrix


class HardwareCompatibilityMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.matrix = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))

    def test_repository_matrix_is_valid(self) -> None:
        self.assertEqual(validate_matrix(self.matrix), [])

    def test_all_first_class_architectures_are_required(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        matrix["architectures"] = [
            item for item in matrix["architectures"] if item["id"] != "riscv64"
        ]
        errors = validate_matrix(matrix)
        self.assertTrue(any("exactly x86_64, aarch64, and riscv64" in item for item in errors))

    def test_duplicate_qemu_profile_ids_are_rejected(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        profiles = matrix["architectures"][0]["qemu_profiles"]
        profiles.append(copy.deepcopy(profiles[0]))
        errors = validate_matrix(matrix)
        self.assertTrue(any("duplicate QEMU profile id" in item for item in errors))

    def test_qemu_validated_capability_requires_evidence(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        capability = matrix["architectures"][0]["capabilities"][0]
        capability["evidence"] = []
        errors = validate_matrix(matrix)
        self.assertTrue(any("needs non-empty evidence" in item for item in errors))

    def test_qemu_validated_capability_must_reference_a_profile(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        matrix["architectures"][0]["capabilities"][0]["profile"] = "nonexistent"
        errors = validate_matrix(matrix)
        self.assertTrue(any("unknown QEMU profile" in item for item in errors))

    def test_under_review_capability_requires_tracking_pr(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        capability = next(
            (
                item for item in matrix["architectures"][0]["capabilities"]
                if item["status"] == "under_review"
            ),
            None,
        )
        if capability is None:
            capability = matrix["architectures"][0]["capabilities"][0]
            capability["status"] = "under_review"
        capability["tracking_prs"] = []
        errors = validate_matrix(matrix)
        self.assertTrue(any("needs positive tracking_prs" in item for item in errors))

    def test_physical_validation_requires_a_named_reference_device(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        physical = matrix["architectures"][0]["physical_support"]
        physical["status"] = "validated"
        errors = validate_matrix(matrix)
        self.assertTrue(any("without a named reference device" in item for item in errors))

    def test_not_tested_hardware_cannot_list_validated_devices(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        physical = matrix["architectures"][0]["physical_support"]
        physical["reference_devices"] = ["unnamed device"]
        errors = validate_matrix(matrix)
        self.assertTrue(any("must not list reference devices" in item for item in errors))

    def test_invalid_component_status_is_rejected(self) -> None:
        matrix = copy.deepcopy(self.matrix)
        matrix["architectures"][0]["hardware_components"][0]["status"] = "supported"
        errors = validate_matrix(matrix)
        self.assertTrue(any("hardware_components" in item and "status is invalid" in item for item in errors))


if __name__ == "__main__":
    unittest.main()
