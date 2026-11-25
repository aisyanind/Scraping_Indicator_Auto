
from sources.bps_normalizer import normalize_dynamic_data


def test_normalize_dynamic_data():
    payload = {
        "status": "OK",
        "data-availability": "available",
        "var": [
            {"val": 299, "label": "Pertumbuhan Ekonomi", "unit": "Persen"}
        ],
        "tahun": [
            {"val": 125, "label": "2025"}
        ],
        "vervar": [
            {"val": 6300, "label": "<b>KALIMANTAN SELATAN</b>"},
            {"val": 6301, "label": "TANAH LAUT"},
        ],
        "datacontent": {
            "630029901250": 5.22,
            "630129901250": 5.14,
        },
    }

    result = normalize_dynamic_data(payload)

    assert len(result) == 2
    assert result[0]["region"] == "KALIMANTAN SELATAN"
    assert result[0]["value"] == 5.22
    assert result[1]["region"] == "TANAH LAUT"


def test_normalize_filters_target_regions():
    payload = {
        "status": "OK",
        "data-availability": "available",
        "var": [{"val": 299, "label": "Pertumbuhan Ekonomi"}],
        "tahun": [{"val": 125, "label": "2025"}],
        "vervar": [
            {"val": 6300, "label": "KALIMANTAN SELATAN"},
            {"val": 6301, "label": "TANAH LAUT"},
        ],
        "datacontent": {
            "630029901250": 5.22,
            "630129901250": 5.14,
        },
    }

    result = normalize_dynamic_data(
        payload,
        target_regions=["TANAH LAUT"],
    )

    assert len(result) == 1
    assert result[0]["region"] == "TANAH LAUT"


def test_normalize_rejects_unavailable_data():
    payload = {
        "status": "OK",
        "data-availability": "unavailable",
    }

    try:
        normalize_dynamic_data(payload)
    except ValueError:
        return

    assert False, "Seharusnya menolak data unavailable"
