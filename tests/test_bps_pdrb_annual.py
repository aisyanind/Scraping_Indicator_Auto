import json
from pathlib import Path
import pytest
from sources.bps_normalizer import (
    BPSNormalizationError,
    normalize_dynamic_data,
    normalize_category_annual_data,
)

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'bps_var_287_year_2024.json'


def test_pdrb_industri_pengolahan_annual_2024_not_a_quarter():
    payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
    result = normalize_category_annual_data(
        payload,
        requested_metric='Kontribusi PDRB Industri Pengolahan (%)',
        target_regions=['Prov. Kalimantan Selatan', 'Kab. Tanah Laut'],
        province_name='Prov. Kalimantan Selatan',
    )
    assert len(result) == 1
    assert result[0]['region'] == 'Prov. Kalimantan Selatan'
    assert result[0]['value'] == 10.95
    assert result[0]['unit'] == 'Persen'
    assert result[0]['period'] == '2024'


def test_pdrb_rejects_non_province_requested_region():
    payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
    with pytest.raises(BPSNormalizationError):
        normalize_category_annual_data(
            payload,
            requested_metric='Kontribusi PDRB Industri Pengolahan (%)',
            target_regions=['Kab. Tanah Laut'],
            province_name='Prov. Kalimantan Selatan',
        )


def test_pdrb_rejects_unavailable_annual_total_without_falling_back_to_quarter():
    payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
    payload['datacontent'].pop('3287012435')
    with pytest.raises(BPSNormalizationError, match='tahunan'):
        normalize_category_annual_data(
            payload,
            requested_metric='Kontribusi PDRB Industri Pengolahan (%)',
            target_regions=['Prov. Kalimantan Selatan'],
            province_name='Prov. Kalimantan Selatan',
        )


def test_category_unmatched_metric_does_not_choose_arbitrarily():
    payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
    with pytest.raises(BPSNormalizationError):
        normalize_category_annual_data(
            payload,
            requested_metric='Tingkat Kemiskinan (%)',
            target_regions=['Prov. Kalimantan Selatan'],
            province_name='Prov. Kalimantan Selatan',
        )


def test_pdrb_key_uses_turvar_and_year_dimension():
    payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
    payload['turvar'][0]['val'] = '9'
    payload['datacontent'] = {k.replace('2870', '2879', 1): v for k, v in payload['datacontent'].items()}
    result = normalize_category_annual_data(
        payload,
        requested_metric='Kontribusi PDRB Industri Pengolahan (%)',
        target_regions=['Prov. Kalimantan Selatan'],
        province_name='Prov. Kalimantan Selatan',
    )
    assert result[0]['value'] == 10.95
