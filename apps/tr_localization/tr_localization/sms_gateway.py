# SPDX-License-Identifier: MIT
"""CC-P431: an SMS provider over a JSON HTTP API, outside the core.

The `sms_providers` hook of this app registers it as `http_json`. A site chooses it with the site
setting `sms_provider`. The site setting `sms_gateway` holds the `url` (HTTPS only) and may hold
`timeout` in seconds. The API key is kept encrypted in the site's password table, never in a site
setting, a log or a delivery record.

The provider sends each message once. It gives the message's delivery id as `reference`, so the
provider can refuse a repeat with HTTP 409. No answer raises `SmsProviderNoAnswerError`: the
delivery becomes "Unknown" and nothing sends the SMS again.
"""

from platform_core.notification_sms import SmsMessage, SmsProviderNoAnswerError, SmsReceipt

SETTING = "sms_gateway"
KEY_DOCTYPE = "SMS Settings"
KEY_FIELD = "sms_gateway_api_key"
DEFAULT_TIMEOUT = 10
HTTP_CONFLICT = 409


class SmsGatewayError(RuntimeError):
    """The provider refused the message or its answer has no tracking number."""


def _http_post(url, *, timeout, **options):
    import requests

    return requests.post(url, timeout=timeout, **options)


def _stored_api_key() -> str | None:
    from frappe.utils.password import get_decrypted_password

    return get_decrypted_password(KEY_DOCTYPE, KEY_DOCTYPE, KEY_FIELD, raise_exception=False)


def save_api_key(api_key: str) -> None:
    """Keep the API key encrypted. Only a System Manager may change it."""
    import frappe
    from frappe.utils.password import set_encrypted_password

    frappe.only_for("System Manager")
    set_encrypted_password(KEY_DOCTYPE, KEY_DOCTYPE, api_key, KEY_FIELD)


class HttpSmsProvider:
    """Send one SMS with one HTTPS request. The answer `{"id": ...}` is the tracking number."""

    def __init__(self, site_config) -> None:
        settings = site_config.get(SETTING) or {}
        self._url = str(settings.get("url") or "")
        if not self._url.startswith("https://"):
            raise SmsGatewayError("The sms_gateway url must use HTTPS.")
        self._timeout = settings.get("timeout") or DEFAULT_TIMEOUT

    def send(self, message: SmsMessage) -> SmsReceipt:
        api_key = _stored_api_key()
        if not api_key:
            raise SmsGatewayError("The SMS provider has no API key.")
        body = {
            "to": message.phone,
            "sender": message.sender_name,
            "text": message.text,
            "template_id": message.template_registration_id,
            "reference": message.delivery_id,
        }
        try:
            response = _http_post(
                self._url,
                json=body,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except OSError:  # requests errors are OSError too. The SMS may have left, so it is not repeated.
            raise SmsProviderNoAnswerError("The SMS provider gave no answer.") from None
        if response.status_code == HTTP_CONFLICT:
            return SmsReceipt(False)
        if not 200 <= response.status_code < 300:
            raise SmsGatewayError(f"The SMS provider refused the message with HTTP {response.status_code}.")
        tracking_id = (response.json() or {}).get("id")
        if not tracking_id:
            raise SmsGatewayError("The SMS provider answer has no tracking number.")
        return SmsReceipt(True, str(tracking_id))
