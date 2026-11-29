import json
from pathlib import Path

import pytest

from sources.bps_api import BPSAPI, BPSAPIError


OPAQUE_URL = (
    "https://kalsel.bps.go.id/id/statistics-table/3/"
    "REdXbUdSVjIzUlJTT0Z5Vy9Rd3ZmQT09/"
    "jumlah-dan-persentase-penduduk-miskin-menurut-kabupaten-kota-"
    "di-provinsi-kalimantan-selatan-2020.html"
)


@pytest.fixture
def client(tmp_path):
    catalog = {
        "domain_id": "6300",
        "indicators": [
            {"var_id": 102, "title": "Jumlah Penduduk Miskin menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
            {"var_id": 103, "title": "Persentase Penduduk Miskin (P0) menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
            {"var_id": 139, "title": "Garis Kemiskinan menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
            {"var_id": 299, "title": "Pertumbuhan Ekonomi Menurut Kabupaten/Kota di Provinsi Kalimantan Selatan"},
        ],
    }
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    return BPSAPI(api_key="test", domain_id="6300", catalog_path=path)


def test_opaque_url_is_parsed_without_treating_binary_payload_as_invalid(client):
    info = client.parse_statistics_table_url(OPAQUE_URL)
    assert info["var_id"] is None
    assert "jumlah dan persentase penduduk miskin" in info["slug"]


def test_opaque_url_and_requested_indicator_resolve_percentage_metadata(client):
    indicator = client.find_indicator_from_url(
        OPAQUE_URL, requested_title="Tingkat Kemiskinan (%)"
    )
    assert indicator["var_id"] == 103


def test_opaque_url_does_not_choose_between_ambiguous_candidates(client):
    with pytest.raises(BPSAPIError, match="ambigu"):
        client.find_indicator_from_url(OPAQUE_URL)


def test_numeric_url_still_uses_exact_var_id(client):
    url = "https://kalsel.bps.go.id/id/statistics-table/2/MTAzIzI=/judul-tabel.html"
    indicator = client.find_indicator_from_url(url)
    assert indicator["var_id"] == 103


def test_poverty_rate_request_excludes_count_and_other_poverty_measures(client):
    indicator = client.find_indicator_from_url(
        OPAQUE_URL, requested_title="[2.a.] Tingkat Kemiskinan (%)"
    )
    assert indicator["var_id"] == 103
    assert "Persentase Penduduk Miskin" in indicator["title"]
