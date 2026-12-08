import unittest

import requests

from mipc_local.app import _status_text

URL = (
    "http://192.168.1.9/ccm/ccm_ptz_ctl.js?dsess=1&dsess_nid=nid-secret"
    "&dsess_sn=TESTSERIAL0042"
)


class StatusTextTests(unittest.TestCase):
    def assertPrivate(self, text: str) -> None:
        for secret in ("192.168.1.9", "TESTSERIAL0042", "nid-secret", "dsess"):
            self.assertNotIn(secret, text)

    def test_transport_errors_show_only_their_kind(self) -> None:
        path = URL.split("192.168.1.9", 1)[1]
        cases = (
            (requests.exceptions.ConnectTimeout(f"timed out: {URL}"), "did not answer in time"),
            (requests.exceptions.ReadTimeout(f"read timed out: {URL}"), "did not answer in time"),
            (
                requests.exceptions.ConnectionError(
                    "HTTPConnectionPool(host='192.168.1.9', port=80): "
                    f"Max retries exceeded with url: {path}"
                ),
                "could not be reached",
            ),
        )
        for exc, words in cases:
            text = _status_text(exc)
            self.assertIn(words, text)
            self.assertPrivate(text)

    def test_an_http_status_is_kept(self) -> None:
        response = requests.Response()
        response.status_code = 404
        exc = requests.exceptions.HTTPError(f"404 for url: {URL}", response=response)
        self.assertEqual(_status_text(exc), "The camera answered HTTP 404")

    def test_other_errors_lose_addresses_and_query_strings(self) -> None:
        text = _status_text(
            OSError("cannot reach 192.168.1.9:80 via /ccm/x.js?dsess_sn=TESTSERIAL0042")
        )
        self.assertIn("cannot reach", text)
        self.assertPrivate(text)

    def test_plain_camera_reasons_stay(self) -> None:
        self.assertEqual(_status_text(RuntimeError("err.busy")), "err.busy")

    def test_wrapped_request_errors_and_host_names(self) -> None:
        import requests

        try:
            try:
                raise requests.ConnectionError(
                    "HTTPConnectionPool(host='camera-name', port=80): refused"
                )
            except requests.ConnectionError as inner:
                raise RuntimeError(str(inner)) from inner
        except RuntimeError as exc:
            self.assertEqual(_status_text(exc), "The camera could not be reached")
        text = _status_text(RuntimeError("HTTPConnectionPool(host='camera-name', port=80)"))
        self.assertNotIn("camera-name", text)
        self.assertIn("host=[camera]", text)

    def test_an_address_never_passes(self) -> None:
        for text in ("no answer from 10.1.2.3", "version 192.168.1.9", "10.1.2.3:80 refused"):
            self.assertNotIn("10.1.2.3", _status_text(RuntimeError(text)))
            self.assertNotIn("192.168.1.9", _status_text(RuntimeError(text)))

    def test_an_implicitly_chained_request_error_shows_its_kind(self) -> None:
        import requests

        try:
            try:
                raise requests.ConnectionError("HTTPConnectionPool(host='x', port=80)")
            except requests.ConnectionError:
                raise RuntimeError("wrapped without from")
        except RuntimeError as exc:
            self.assertIsNone(exc.__cause__)
            self.assertEqual(_status_text(exc), "The camera could not be reached")


if __name__ == "__main__":
    unittest.main()
