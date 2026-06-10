from soccer.inspection import normalize_mac


def test_normalize_mac_colon_lowercase():
    assert normalize_mac("a1:b2:c3:d4:e5:f6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_no_separators():
    assert normalize_mac("a1b2c3d4e5f6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_dash_separators():
    assert normalize_mac("A1-B2-C3-D4-E5-F6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_leaves_garbage_for_validator():
    # Not 12 hex digits — return stripped/upper so the field validator rejects.
    assert normalize_mac("not-a-mac") == "NOT-A-MAC"


def test_normalize_mac_rejects_hex_embedded_in_junk():
    # Harvesting hex out of arbitrary text would make copy-paste
    # contamination indistinguishable from an intentional MAC.
    assert normalize_mac("xxA1B2C3D4E5F6yy") == "XXA1B2C3D4E5F6YY"


def test_normalize_mac_rejects_unsupported_separators():
    assert normalize_mac("A1/B2/C3/D4/E5/F6") == "A1/B2/C3/D4/E5/F6"


def test_normalize_mac_dotted_groups():
    assert normalize_mac("a1b2.c3d4.e5f6") == "A1:B2:C3:D4:E5:F6"
