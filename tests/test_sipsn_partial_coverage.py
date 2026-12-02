from types import SimpleNamespace

from engine import run_indicator


KALSEL_KABKOTA = [
    "Kab. Tanah Laut", "Kab. Kotabaru", "Kab. Banjar", "Kab. Barito Kuala",
    "Kab. Tapin", "Kab. Hulu Sungai Selatan", "Kab. Hulu Sungai Tengah",
    "Kab. Hulu Sungai Utara", "Kab. Tabalong", "Kab. Tanah Bumbu",
    "Kab. Balangan", "Kota Banjarmasin", "Kota Banjarbaru",
]


def test_sipsn_tst_partial_regions_remain_success_and_missing_are_none(monkeypatch):
    monkeypatch.setattr(
        run_indicator,
        "parse_instruction",
        lambda *args, **kwargs: SimpleNamespace(
            target_wilayahs=KALSEL_KABKOTA,
            coverage_scope="KABKOTA",
        ),
    )

    extracted = SimpleNamespace(
        status="SUCCESS",
        value={
            "Kab. Tanah Laut": 60.0,
            "Kab. Banjar": 51.0,
        },
        evidence=["source=SIPSN"],
        message="Data berhasil diekstrak.",
    )

    result = run_indicator._validate_extracted_scope(
        extracted,
        (
            "Kode TST | Timbulan Sampah Terolah di Fasilitas "
            "Pengolahan Sampah (%)"
        ),
        "Prov. Kalimantan Selatan",
        "ALL",
    )

    assert result.status == "SUCCESS"
    assert result.value["Kab. Tanah Laut"] == 60.0
    assert result.value["Kab. Banjar"] == 51.0
    assert len(result.value) == 13
    assert result.value["Kab. Kotabaru"] is None
    assert "coverage_partial_allowed=true" in result.evidence
    assert "coverage_matched=2" in result.evidence
    assert "coverage_missing_count=11" in result.evidence


def test_sipsn_tst_detector_does_not_match_other_indicators():
    assert run_indicator._is_sipsn_tst_indicator(
        "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%)"
    )
    assert not run_indicator._is_sipsn_tst_indicator(
        "Persentase Rumah Tangga dengan Akses Air Minum Layak"
    )
