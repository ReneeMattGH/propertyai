"""PDF text dimension hints come back as plain metres, not (value, unit) tuples.

A two-storey drawing set whose text layer carried room sizes such as
17'0"X16'0" crashed the building pipeline with "'<=' not supported between
instances of 'float' and 'tuple'" before any geometry was built.
"""
import pytest

from reconciled_pipeline import _extract_dimension_hints


def test_pairs_and_singles_are_metres():
    pairs, singles = _extract_dimension_hints("MASTER BED\n17'0\"X16'0\"\n45'\n3.5m\n")
    assert pairs == [pytest.approx((5.1816, 4.8768), abs=1e-4)]
    assert all(isinstance(value, float) for value in singles)
    assert pytest.approx(13.716, abs=1e-3) in singles
    assert 3.5 in singles


def test_metric_pairs_are_metres():
    pairs, _ = _extract_dimension_hints("BEDROOM\n3600 x 4200\n3.6 x 4.2 m")
    assert pairs == [pytest.approx((3.6, 4.2), abs=1e-6)] * 2
