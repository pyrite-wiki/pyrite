"""Request options and the HEAD-to-GET fallback in the URL checker."""

from urllib.error import HTTPError

import pytest

from pyrite.services.url_checker import URLChecker


def test_checker_rejects_a_concurrency_limit_it_cannot_apply():
    with pytest.raises(TypeError, match="max_concurrent"):
        URLChecker(None, max_concurrent=2)


@pytest.mark.control(reason="HEAD and its GET fallback already identify the same client")
def test_get_fallback_keeps_the_url_and_user_agent(monkeypatch):
    url = "https://example.invalid/source?part=2"
    seen = []

    def open_request(self, req):
        method = req.get_method()
        seen.append((method, req.full_url, req.get_header("User-agent")))
        raise HTTPError(req.full_url, 405 if method == "HEAD" else 410, "Gone", {}, None)

    monkeypatch.setattr(URLChecker, "_urlopen", open_request)
    result = URLChecker(None).check_url(url)

    agent = "Pyrite-QA/1.0 (URL liveness check)"
    assert seen == [("HEAD", url, agent), ("GET", url, agent)]
    assert result.status_code == 410
    assert not result.ok
