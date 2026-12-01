"""Таймауты сетевых вызовов: gspread-клиент и экспорт PDF."""
from unittest.mock import MagicMock, patch

import pytest

from app.services import google_sheets
from app.services.google_sheets import GoogleSheetsClient
from app.services.pdfservice import PDFService


def _real_client_from_fake_credentials():
    """gspread.Client настоящий (с настоящим HTTPClient), credentials и сессия замоканы."""
    import gspread

    real_authorize = gspread.authorize
    return lambda creds: real_authorize(None, session=MagicMock())


@pytest.fixture
def patched_creds(tmp_path):
    creds_file = tmp_path / "credentials.json"
    creds_file.write_text("{}")
    with patch.object(google_sheets, "GOOGLE_CREDENTIALS_PATH", str(creds_file)), \
         patch.object(google_sheets.ServiceAccountCredentials, "from_json_keyfile_name",
                      return_value=MagicMock()), \
         patch.object(google_sheets.gspread, "authorize",
                      side_effect=_real_client_from_fake_credentials()):
        yield


def test_create_client_sets_timeout(patched_creds):
    client = GoogleSheetsClient._create_client()
    assert client.http_client.timeout == (5, 60)


def test_reconnect_sets_timeout(patched_creds):
    gs = object.__new__(GoogleSheetsClient)
    with patch.object(google_sheets, "SPREADSHEET_ID", "sid"), \
         patch.object(google_sheets.gspread.Client, "open_by_key", return_value=MagicMock()):
        gs._reconnect()
    assert gs._client.http_client.timeout == (5, 60)


@pytest.mark.asyncio
async def test_pdf_export_passes_timeout():
    svc = object.__new__(PDFService)
    svc._creds = MagicMock(token="t")
    svc._spreadsheet_id = "sid"
    resp = MagicMock(content=b"%PDF")
    with patch("google.auth.transport.requests.Request"), \
         patch("app.services.pdfservice.requests.get", return_value=resp) as mock_get:
        out = await svc.get_pdf_bytes(1, "A1:B2")
    assert out == b"%PDF"
    assert mock_get.call_args.kwargs.get("timeout") == (5, 60)


# ---------------------------------------------------------------------------
# Ленивое открытие таблицы: сбой сети при старте не должен «залипать»
# ---------------------------------------------------------------------------

def _dns_error():
    from google.auth.exceptions import TransportError
    return TransportError("Failed to resolve 'oauth2.googleapis.com'")


def test_init_does_not_touch_network(patched_creds):
    with patch.object(google_sheets.gspread.Client, "open_by_key",
                      side_effect=_dns_error()) as mock_open:
        gs = GoogleSheetsClient()
    mock_open.assert_not_called()
    assert gs is not None


def test_spreadsheet_opened_lazily_and_cached(patched_creds):
    ss = MagicMock()
    with patch.object(google_sheets.gspread.Client, "open_by_key",
                      return_value=ss) as mock_open:
        gs = GoogleSheetsClient()
        assert gs._spreadsheet is ss
        assert gs._spreadsheet is ss
    mock_open.assert_called_once()


def test_open_failure_recovers_on_next_call(patched_creds):
    """DNS упал при первом обращении — следующий вызов переоткрывает таблицу."""
    ss = MagicMock()
    ss.worksheet.return_value = "ws"
    with patch.object(google_sheets.gspread.Client, "open_by_key",
                      side_effect=[_dns_error(), _dns_error(), ss]), \
         patch.object(google_sheets, "SPREADSHEET_ID", "sid"):
        gs = GoogleSheetsClient()
        # первый вызов: исходная попытка + один повтор после reconnect — оба падают
        with pytest.raises(Exception):
            gs._get_techlist_worksheet()
        # сеть вернулась — без перезапуска бота всё работает
        assert gs._get_techlist_worksheet() == "ws"


def test_transport_error_retried_once_with_reconnect(patched_creds):
    ss = MagicMock()
    ss.worksheet.return_value = "ws"
    with patch.object(google_sheets.gspread.Client, "open_by_key",
                      side_effect=[_dns_error(), ss]):
        gs = GoogleSheetsClient()
        assert gs._get_techlist_worksheet() == "ws"


def test_transport_error_retried_even_when_not_idempotent(patched_creds):
    """Токен не получен → запрос не уходил, повтор безопасен и для insert/delete."""
    gs = GoogleSheetsClient()
    gs._reconnect = MagicMock()
    fn = MagicMock(side_effect=[_dns_error(), "ok"])
    assert gs._call(fn, idempotent=False) == "ok"
    gs._reconnect.assert_called_once()
