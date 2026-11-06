import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from livetrans.translation_providers import (
    OpenAIProvider,
    TranslationFailed,
    TranslationRefused,
    TranslationUnavailable,
)


def server(script):
    """A small OpenAI-compatible server that answers from `script(request) -> (status, chunks)`."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            body = {"object": "list", "data": [
                {"id": name, "object": "model", "created": 0, "owned_by": "x"} for name in ("a", "b")
            ]}
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            requests.append((self.path, self.headers.get("authorization"), request))
            status, chunks = script(request)
            self.send_response(status)
            if status != 200:
                self.send_header("content-type", "application/json")
                self.end_headers()
                # A script can give the error message in place of the chunks.
                message = chunks if isinstance(chunks, str) else "nope"
                self.wfile.write(json.dumps({"error": {"message": message}}).encode())
                return
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for content, reason in chunks:
                delta = {"content": content} if content is not None else {}
                body = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, requests


@pytest.fixture
def provider_for(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    started = []

    def make(script):
        httpd, requests = server(script)
        started.append(httpd)
        provider = OpenAIProvider("test-model", f"http://127.0.0.1:{httpd.server_port}/v1")
        provider.client = provider.client.with_options(max_retries=0)
        return provider, requests

    yield make
    for httpd in started:
        httpd.shutdown()


def translate(provider, history=(), final=True, should_cancel=lambda: False):
    return provider.translate("be a translator", "hello", list(history), final, should_cancel)


def test_streams_text_and_sends_system_and_history(provider_for):
    provider, requests = provider_for(lambda _: (200, [("你", None), ("好。", None), (None, "stop")]))
    assert translate(provider, history=[("a", "甲")]) == "你好。"
    path, auth, body = requests[0]
    assert path == "/v1/chat/completions"
    assert auth == "Bearer not-needed"
    assert body["model"] == "test-model" and body["stream"] is True
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "user"]
    assert body["messages"][0]["content"] == "be a translator"
    assert "cache_control" not in json.dumps(body)


def test_reasoning_text_is_removed(provider_for):
    provider, _ = provider_for(lambda _: (200, [("<think>hmm\nlet me", None), (" see</think>\n", None), ("你好。\n\n再见。", "stop")]))
    assert translate(provider) == "你好。\n再见。"


def test_content_filter_counts_as_refusal(provider_for):
    provider, _ = provider_for(lambda _: (200, [("", "content_filter")]))
    with pytest.raises(TranslationRefused):
        translate(provider)


def test_bad_key_stops_translation(provider_for):
    provider, _ = provider_for(lambda _: (401, []))
    with pytest.raises(TranslationFailed, match="API Key"):
        translate(provider)


def test_unknown_model_stops_translation(provider_for):
    provider, _ = provider_for(lambda _: (404, []))
    with pytest.raises(TranslationFailed, match="test-model"):
        translate(provider)


def test_server_error_is_temporary(provider_for):
    provider, _ = provider_for(lambda _: (500, []))
    with pytest.raises(TranslationUnavailable):
        translate(provider)


def test_partial_request_can_be_cancelled(provider_for):
    provider, _ = provider_for(lambda _: (200, [("你", None), ("好", "stop")]))
    assert translate(provider, final=False, should_cancel=lambda: True) is None


def test_official_service_needs_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(TranslationFailed, match="API Key"):
        OpenAIProvider("gpt")


OK = (200, [("译文", None), (None, "stop")])


def test_thinking_off_asks_for_no_reasoning(provider_for):
    provider, requests = provider_for(lambda _: OK)
    translate(provider)
    assert requests[-1][2]["reasoning_effort"] == "none"


def test_thinking_level_is_passed_on(provider_for):
    provider, requests = provider_for(lambda _: OK)
    provider.set_thinking("high")
    translate(provider)
    assert requests[-1][2]["reasoning_effort"] == "high"


def test_service_default_sends_no_reasoning_field(provider_for):
    provider, requests = provider_for(lambda _: OK)
    provider.set_thinking("default")
    translate(provider)
    assert "reasoning_effort" not in requests[-1][2]


def test_model_refusing_the_level_still_translates_and_is_not_asked_again(provider_for):
    def script(request):
        if "reasoning_effort" in request:
            return 400, "Unsupported parameter: reasoning_effort"
        return OK

    provider, requests = provider_for(script)
    assert translate(provider) == "译文"
    assert provider.no_reasoning == {"test-model"}
    assert translate(provider) == "译文"
    assert ["reasoning_effort" in r[2] for r in requests] == [True, False, False]


def test_other_bad_requests_are_not_retried(provider_for):
    provider, requests = provider_for(lambda _: (400, "messages too long"))
    with pytest.raises(TranslationFailed, match="messages too long"):
        translate(provider)
    assert len(requests) == 1


def test_deepseek_turns_thinking_off_its_own_way(monkeypatch):
    provider = OpenAIProvider("deepseek-flash", "https://api.deepseek.com/v1", "key")
    assert provider._reasoning_fields() == {"extra_body": {"thinking": {"type": "disabled"}}}
    provider.set_thinking("high")
    assert provider._reasoning_fields() == {"reasoning_effort": "high"}


def test_models_are_listed(provider_for):
    provider, _ = provider_for(lambda _: OK)
    assert [m["id"] for m in provider.list_models()] == ["a", "b"]

