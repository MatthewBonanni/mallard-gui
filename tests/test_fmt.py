"""Numbers as the UI shows them: comma digit groups; scientific notation and decimals as they were."""

from __future__ import annotations

from mallard_gui.ui.fmt import grouped, number


def test_whole_numbers_group_with_commas_and_the_rest_keeps_its_form() -> None:
    assert grouped(2097152) == "2,097,152" and grouped(-1234) == "-1,234" and grouped(999) == "999"
    assert number(1234567) == "1,234,567"
    assert number(1.5e6) == "1.500e+06" and number(0.01881) == "0.01881" and number(1234.5) == "1234"


def test_a_tile_number_fits_in_seven_characters_or_so_never_rounding_into_another_form() -> None:
    from mallard_gui.ui.fmt import compact

    assert [compact(v) for v in (99993.2, 1.208, 9.05e-06, 3.031e6, 9999.6, -1.5e-12)] == [
        "9.999e4",
        "1.208",
        "9.05e-6",
        "3.031e6",
        "1e4",
        "-1.5e-12",
    ]
    assert compact(19200) == "19,200" and compact(float("nan")) == "nan"
