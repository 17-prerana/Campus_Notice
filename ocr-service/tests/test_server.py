import io
import os

import fitz
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

import server


TOKEN = 'x' * 40


def pdf_bytes(*pages: str) -> bytes:
    document = fitz.open()
    for text in pages:
        page = document.new_page()
        page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def scanned_pdf_bytes(*pages: str) -> bytes:
    document = fitz.open()
    for text in pages:
        image = Image.new('RGB', (1000, 300), 'white')
        ImageDraw.Draw(image).text((40, 100), text, fill='black')
        stream = io.BytesIO()
        image.save(stream, format='PNG')
        page = document.new_page(width=1000, height=300)
        page.insert_image(page.rect, stream=stream.getvalue())
    data = document.tobytes()
    document.close()
    return data


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv('OCR_SHARED_SECRET', TOKEN)
    monkeypatch.setenv('OCR_MAX_UPLOAD_BYTES', str(4 * 1024 * 1024))
    return TestClient(server.app)


def test_health_is_public_and_ready_is_safe(client):
    assert client.get('/health').json()['status'] == 'healthy'
    ready = client.get('/ready')
    assert ready.status_code in (200, 503)
    assert 'OCR_SHARED_SECRET' not in ready.text
    assert '/usr/' not in ready.text


def test_invalid_authentication_is_rejected(client):
    response = client.post('/ocr', files={'file': ('notice.pdf', pdf_bytes('Notice'), 'application/pdf')}, headers={'X-OCR-Token': 'wrong'})
    assert response.status_code == 401
    assert response.json()['detail']['error_code'] == 'authentication'


def test_text_pdf_uses_embedded_text(client):
    response = client.post('/ocr', files={'file': ('notice.pdf', pdf_bytes('Embedded notice text'), 'application/pdf')}, headers={'X-OCR-Token': TOKEN})
    assert response.status_code == 200
    assert response.json()['ocr_engine'] == 'embedded_text'
    assert '[Page 1]' in response.json()['text']


def test_multipage_scanned_pdf_preserves_order(monkeypatch, client):
    monkeypatch.setattr(server, '_tesseract_check', lambda: ('tesseract 5', ['eng']))
    outputs = iter(['First scanned page', 'Second scanned page'])
    monkeypatch.setattr(server, '_ocr_image', lambda _data: next(outputs))
    response = client.post('/ocr', files={'file': ('scan.pdf', scanned_pdf_bytes('one', 'two'), 'application/pdf')}, headers={'X-OCR-Token': TOKEN})
    assert response.status_code == 200
    assert response.json()['ocr_engine'] == 'tesseract'
    assert response.json()['text'].index('First scanned page') < response.json()['text'].index('Second scanned page')


def test_missing_tesseract_is_reported(monkeypatch, client):
    monkeypatch.setattr(server, '_tesseract_check', lambda: (_ for _ in ()).throw(server.OCRServiceError('Tesseract OCR is unavailable.', 503, 'ocr_unavailable')))
    response = client.post('/ocr', files={'file': ('scan.pdf', scanned_pdf_bytes('one'), 'application/pdf')}, headers={'X-OCR-Token': TOKEN})
    assert response.status_code == 503
    assert response.json()['detail']['error_code'] == 'ocr_unavailable'


def test_invalid_pdf_is_rejected(client):
    response = client.post('/ocr', files={'file': ('bad.pdf', b'not a pdf', 'application/pdf')}, headers={'X-OCR-Token': TOKEN})
    assert response.status_code == 422
    assert response.json()['detail']['error_code'] == 'invalid_pdf'


def test_oversized_upload_is_rejected(monkeypatch, client):
    monkeypatch.setenv('OCR_MAX_UPLOAD_BYTES', '10')
    response = client.post('/ocr', files={'file': ('large.pdf', b'01234567890', 'application/pdf')}, headers={'X-OCR-Token': TOKEN})
    assert response.status_code == 413
    assert response.json()['detail']['error_code'] == 'file_too_large'


def test_missing_secret_disables_ready(monkeypatch, client):
    monkeypatch.delenv('OCR_SHARED_SECRET', raising=False)
    response = client.get('/ready')
    assert response.status_code == 503
    assert response.json()['success'] is False
