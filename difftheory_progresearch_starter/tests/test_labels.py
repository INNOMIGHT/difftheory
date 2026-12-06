import pytest
from progression_research.labels import ordinal_rank, progression_label


def test_division_mapping():
    assert ordinal_rank("SILVER", "III") == 9
    assert ordinal_rank("GOLD", "IV") == 12


def test_binary_label():
    assert progression_label(("SILVER", "III"), ("SILVER", "II")) == 1
    assert progression_label(("SILVER", "III"), ("SILVER", "III")) == 0
    assert progression_label(("GOLD", "IV"), ("SILVER", "I")) == 0


def test_master_excluded():
    with pytest.raises(ValueError):
        ordinal_rank("MASTER", "I")
