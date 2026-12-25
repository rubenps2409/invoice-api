from invoice_api.config import settings


async def test_the_features_are_public_and_hold_no_secret(client):
    response = await client.get("/api/features")

    assert response.status_code == 200
    body = response.json()
    assert body["max_invoice_text_chars"] == settings.MAX_INVOICE_TEXT_CHARS
    assert body["max_upload_bytes"] == settings.MAX_UPLOAD_BYTES
    assert set(body) == {
        "email_enabled",
        "require_email_verification",
        "max_invoice_text_chars",
        "max_upload_bytes",
        "max_pdf_pages",
        "max_scanned_pdf_pages",
        "max_batch_items",
        "trash_retention_days",
    }


async def test_email_is_enabled_only_with_a_server_and_a_sender(client, monkeypatch):
    assert (await client.get("/api/features")).json()["email_enabled"] is False
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    assert (await client.get("/api/features")).json()["email_enabled"] is False
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@example.test")

    assert (await client.get("/api/features")).json()["email_enabled"] is True
