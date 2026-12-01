"""Deterministic tests for GitHub release asset download recovery."""
import io
import unittest
import urllib.error
from unittest.mock import patch

from aaa_engine.asset_download import download_asset

URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/test.csv.gz"


def fetch(**kwargs):
    return download_asset(URL, user_agent="test", timeout=5, max_bytes=8, **kwargs)


class AssetDownloadTests(unittest.TestCase):
    @patch("aaa_engine.asset_download.time.sleep")
    @patch("aaa_engine.asset_download.urllib.request.urlopen")
    def test_expired_redirect_retries_original_url(self, opener, sleep):
        opener.side_effect = [
            urllib.error.HTTPError("https://release-assets.example/signed", 618,
                                   "jwt:expired", {}, None),
            io.BytesIO(b"data"),
        ]
        self.assertEqual(fetch(), b"data")
        first, second = [c.args[0] for c in opener.call_args_list]
        self.assertEqual(first.full_url, URL)
        self.assertTrue(second.full_url.startswith(URL + "?_aaa_retry="))
        self.assertEqual(second.get_header("Cache-control"), "no-cache")
        sleep.assert_called_once_with(1)

    @patch("aaa_engine.asset_download.time.sleep")
    @patch("aaa_engine.asset_download.urllib.request.urlopen")
    def test_retry_limit_and_backoff(self, opener, sleep):
        opener.side_effect = urllib.error.URLError("temporary failure")
        with self.assertRaises(urllib.error.URLError):
            fetch()
        self.assertEqual(opener.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])
        self.assertEqual(len({c.args[0].full_url for c in opener.call_args_list}), 3)

    @patch("aaa_engine.asset_download.time.sleep")
    @patch("aaa_engine.asset_download.urllib.request.urlopen")
    def test_permanent_error_not_retried(self, opener, sleep):
        opener.side_effect = urllib.error.HTTPError(URL, 404, "not found", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            fetch()
        opener.assert_called_once()
        sleep.assert_not_called()

    @patch("aaa_engine.asset_download.urllib.request.urlopen")
    def test_oversized_response_fails_closed(self, opener):
        opener.return_value = io.BytesIO(b"123456789")
        with self.assertRaisesRegex(ValueError, "exceeds"):
            fetch()
        opener.assert_called_once()

    @patch("aaa_engine.asset_download.urllib.request.urlopen")
    def test_normal_download(self, opener):
        opener.return_value = io.BytesIO(b"good")
        self.assertEqual(fetch(), b"good")
        opener.assert_called_once()


if __name__ == "__main__":
    unittest.main()
