import pytest
from sources.satudata_normalizer import normalize_iklh_rows


def test_normalize_province_rows_for_kalsel():
    rows = [
        {"IKLH 2024": "73.53", "Provinsi": "NASIONAL"},
        {"IKLH 2024": "75.59", "Provinsi": "Kalimantan Selatan"},
    ]
    assert normalize_iklh_rows(rows, 2024, "provinsi", ["Prov. Kalimantan Selatan"]) == {
        "Prov. Kalimantan Selatan": 75.59
    }


def test_normalize_kabupaten_rows_filters_other_provinces():
    rows = [
        {"IKLH 2024": "80.0", "Provinsi": "Kalimantan Timur", "Kabupaten/Kota": "Kabupaten A"},
        {"IKLH 2024": "70.5", "Provinsi": "Kalimantan Selatan", "Kabupaten/Kota": "Kabupaten Tanah Laut"},
    ]
    assert normalize_iklh_rows(rows, 2024, "kabupaten_kota", ["Kab. Tanah Laut"]) == {
        "Kab. Tanah Laut": 70.5
    }


def test_normalizer_rejects_missing_value_column():
    with pytest.raises(ValueError, match="Kolom nilai IKLH"):
        normalize_iklh_rows([{"Provinsi": "Kalimantan Selatan"}], 2024, "provinsi")
