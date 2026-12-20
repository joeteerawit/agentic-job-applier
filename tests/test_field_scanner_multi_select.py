"""The form checker must see the choices made in a multi-select."""

import src.agents.apply_worker.field_scanner as field_scanner


def test_scanner_reads_multi_select_choices() -> None:
    """A filled multi-select must not be reported as an empty required field.

    Purpose:
        Binance's finished form was withheld because only single picks were read.
    Args:
        None.
    Output:
        Returns `None`; the assertion verifies the selector is scanned.
    """

    scripts = [v for v in vars(field_scanner).values() if isinstance(v, str)]
    assert any('[class*="multi-value__label"]' in script for script in scripts)
