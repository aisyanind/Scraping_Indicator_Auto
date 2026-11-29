import json

from sources.bps_api import BPSAPI


def _client(tmp_path):
    catalog = {
        "domain_id": "6300",
        "indicators": [
            {"var_id": 103, "title": "Persentase Penduduk Miskin (P0) menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
            {"var_id": 299, "title": "Pertumbuhan Ekonomi Menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
        ],
    }
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    return BPSAPI(api_key="test-key", domain_id="6300", catalog_path=path)


def test_resolves_indicator_id_from_bps_statistics_table_url(tmp_path):
    client = _client(tmp_path)
    url = "https://kalsel.bps.go.id/id/statistics-table/2/MTAzIzI=/persentase-penduduk-miskin--p0-.html"

    result = client.find_indicator_from_url(url)

    assert result["var_id"] == 103
    assert result["title"].startswith("Persentase Penduduk Miskin")


def test_resolves_growth_indicator_from_url_id_even_if_slug_is_short(tmp_path):
    client = _client(tmp_path)
    url = "https://kalsel.bps.go.id/id/statistics-table/2/Mjk5IzI=/pertumbuhan-ekonomi.html"

    result = client.find_indicator_from_url(url)

    assert result["var_id"] == 299


def test_rejects_url_id_that_is_not_in_local_catalog(tmp_path):
    client = _client(tmp_path)
    url = "https://kalsel.bps.go.id/id/statistics-table/2/OTk5IzI=/indikator-tidak-ada.html"

    try:
        client.find_indicator_from_url(url)
    except Exception as exc:
        assert "var_id 999" in str(exc)
    else:
        raise AssertionError("Expected unknown URL var_id to be rejected")


def test_rejects_non_bps_statistics_table_url(tmp_path):
    client = _client(tmp_path)

    try:
        client.find_indicator_from_url("https://example.com/statistics-table/2/MTAzIzI=/foo.html")
    except Exception as exc:
        assert "URL tabel statistik BPS" in str(exc)
    else:
        raise AssertionError("Expected non-BPS URL to be rejected")
