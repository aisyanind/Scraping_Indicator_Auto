from sources.bps_normalizer import normalize_dynamic_data


def _payload(total="11.61"):
    return {
        "status": "OK",
        "data-availability": "available",
        "var": [{"val": 299, "label": "Distribusi PDRB Menurut Lapangan Usaha", "unit": "Persen"}],
        "tahun": [{"val": 125, "label": "2025"}],
        "vervar": [{"val": 6300, "label": "KALIMANTAN SELATAN"}, {"val": 6301, "label": "TANAH LAUT"}],
        "turvar": [
            {"val": 1, "label": "Pertanian, Kehutanan, dan Perikanan"},
            {"val": 3, "label": "Industri Pengolahan"},
        ],
        "turtahun": [
            {"val": 1, "label": "Triwulan I"},
            {"val": 2, "label": "Triwulan II"},
            {"val": 3, "label": "Triwulan III"},
            {"val": 4, "label": "Triwulan IV"},
            {"val": 5, "label": "Jumlah"},
        ],
        "datacontent": {
            "6300 299 3 125 1": "12.06",
            "6300 299 3 125 2": "11.49",
            "6300 299 3 125 3": "11.16",
            "6300 299 3 125 4": "11.79",
            "6300 299 3 125 5": total,
            "6301 299 3 125 5": "10.80",
            "6300 299 1 125 5": "11.95",
        },
    }


def test_selects_requested_category_and_total_dimension():
    records = normalize_dynamic_data(
        _payload(), target_text="Distribusi PDRB Industri Pengolahan", target_regions=["KALIMANTAN SELATAN"]
    )
    assert len(records) == 1
    assert records[0]["category"] == "Industri Pengolahan"
    assert records[0]["aggregate"] == "Jumlah"
    assert records[0]["value"] == 11.61


def test_missing_aggregate_is_preserved_as_null_not_quarter_fallback():
    records = normalize_dynamic_data(
        _payload(total=None), target_text="Industri Pengolahan", target_regions=["KALIMANTAN SELATAN"]
    )
    assert len(records) == 1
    assert records[0]["value"] is None
    assert records[0]["status"] == "not_available"


def test_concatenated_datacontent_keys_are_decoded_from_dimension_metadata():
    payload = _payload()
    payload["datacontent"] = {"630029931255": "11.61"}
    records = normalize_dynamic_data(
        payload, target_text="Industri Pengolahan", target_regions=["KALIMANTAN SELATAN"]
    )
    assert len(records) == 1
    assert records[0]["value"] == 11.61
