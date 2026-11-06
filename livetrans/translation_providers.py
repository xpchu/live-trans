"""The translation services: Claude, and anything that speaks the OpenAI API."""
import os
import re

from .i18n import tr
from .settings import EFFORT_LEVELS, SERVICE_DEFAULT, THINKING_OFF


class TranslationFailed(Exception):
    """Translating cannot work at all, for example because of a bad API key."""


class TranslationUnavailable(Exception):
    """This request failed, but a later one may well succeed."""


class TranslationRefused(Exception):
    """The model declined to translate this text."""


def transcript_message(text):
    return {"role": "user", "content": f"<transcript>\n{text}\n</transcript>"}


def conversation(text, history):
    """One turn per finished segment, then the new text."""
    messages = []
    for source, translation in history:
        messages.append(transcript_message(source))
        messages.append({"role": "assistant", "content": translation})
    messages.append(transcript_message(text))
    return messages


def build_messages(text, history):
    """The conversation for a Claude request.

    The cache marker goes on the newest finished translation, not on the new text, so
    partial requests read the cache without writing short-lived text into it.
    """
    messages = conversation(text, history)
    if history:
        messages[-2]["content"] = [
            {"type": "text", "text": messages[-2]["content"], "cache_control": {"type": "ephemeral"}}
        ]
    return messages


def clean_lines(text):
    lines = (line.strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def extract_text(message):
    """Final text of a Claude response. A fallback block marks a model switch mid-stream,
    so text before the last one is a discarded partial answer."""
    parts = []
    for block in message.content:
        if block.type == "fallback":
            parts = []
        elif block.type == "text":
            parts.append(block.text)
    return clean_lines("".join(parts))


# The server-side refusal fallback is not available on every model and the Models API does
# not say which. On any other model a refusal simply shows the subtitle as untranslated.
FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


def describe_model(model):
    """What a translation needs to know about a model from the Models API."""
    capabilities = model.model_dump(mode="json").get("capabilities") or {}

    def supported(*path):
        node = capabilities
        for key in path:
            node = (node or {}).get(key)
        return bool((node or {}).get("supported"))

    # Some models refuse "disabled" and turn thinking off with "between_tools" instead.
    thinking_off = next(
        (name for name in ("disabled", "between_tools") if supported("thinking", "types", name)), None
    )
    return {
        "id": model.id,
        "name": model.display_name,
        "efforts": [level for level in EFFORT_LEVELS if supported("effort", level)],
        "thinking_off": thinking_off,
        "adaptive": supported("thinking", "types", "adaptive"),
    }


def effective_thinking(model, choice):
    """The closest thing to `choice` that this model supports: THINKING_OFF or an effort."""
    efforts = model.get("efforts") or []
    if choice == THINKING_OFF and (model.get("thinking_off") or not efforts):
        return THINKING_OFF
    return choice if choice in efforts else (efforts[0] if efforts else THINKING_OFF)


def thinking_request(model, choice):
    """The request fields that give this model the chosen amount of thinking."""
    level = effective_thinking(model, choice)
    efforts = model.get("efforts") or []
    request = {}
    if level == THINKING_OFF:
        if model.get("thinking_off"):
            request["thinking"] = {"type": model["thinking_off"]}
        if efforts:
            request["output_config"] = {"effort": efforts[0]}
    else:
        if model.get("adaptive"):
            request["thinking"] = {"type": "adaptive"}
        request["output_config"] = {"effort": level}
    return request


class ClaudeProvider:
    def __init__(self, model, thinking=THINKING_OFF, api_key=None, max_retries=2):
        import anthropic

        self.anthropic = anthropic
        self.model = model
        self.thinking = thinking
        self.described = {}  # model id: what the Models API said about it
        # Without a key of its own, the SDK reads ANTHROPIC_API_KEY.
        self.client = anthropic.Anthropic(api_key=api_key, timeout=20.0, max_retries=max_retries)

    def set_model(self, model):
        self.model = model

    def set_thinking(self, thinking):
        self.thinking = thinking

    def list_models(self):
        """Every model this key can use, newest first. Raises TranslationUnavailable."""
        try:
            models = [describe_model(model) for model in self.client.models.list(limit=100)]
        except (self.anthropic.APIError, TypeError) as e:  # TypeError: no credentials
            raise TranslationUnavailable(str(e)) from e
        self.described.update((model["id"], model) for model in models)
        return models

    def _request(self):
        if self.model not in self.described:
            self.described[self.model] = describe_model(self.client.models.retrieve(self.model))
        request = {
            "model": self.model,
            **thinking_request(self.described[self.model], self.thinking),
        }
        if self.model in FALLBACK_MODELS:
            request["betas"] = ["server-side-fallback-2026-07-01"]
            request["fallbacks"] = "default"
        return request

    def translate(self, system, text, history, final, should_cancel):
        """Returns the translation, or None if `should_cancel` said to give up on it."""
        anthropic = self.anthropic
        # Newer speech is about to replace a partial result, and a stalled partial request
        # would hold up the final one behind it, so give up on it quickly.
        client = self.client if final else self.client.with_options(timeout=5.0, max_retries=0)
        try:
            with client.beta.messages.stream(
                max_tokens=4096,
                system=system,
                messages=build_messages(text, history),
                **self._request(),
            ) as stream:
                for _ in stream.text_stream:
                    if should_cancel():
                        return None
                message = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise TranslationFailed(tr("Claude API Key 无效，请在设置里检查。")) from e
        except TypeError as e:
            # With no credentials configured at all, the SDK raises TypeError.
            if "authentication" not in str(e):
                raise
            raise TranslationFailed(tr("还没有填写 Claude API Key，请在设置里填写。")) from e
        except anthropic.NotFoundError as e:
            raise TranslationFailed(tr("找不到 Claude 模型：{model}", model=self.model)) from e
        except anthropic.BadRequestError as e:
            raise TranslationFailed(tr("Claude API 请求无效：{error}", error=e.message)) from e
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            raise TranslationUnavailable(str(e)) from e
        if message.stop_reason == "refusal":
            raise TranslationRefused()
        return extract_text(message)


# Reasoning models on OpenAI-compatible servers often put their reasoning in the text.
_THINKING = re.compile(r"<think>.*?(</think>|$)", re.DOTALL)
_REASONING_REFUSED = re.compile(r"reasoning|thinking|effort", re.IGNORECASE)


class OpenAIProvider:
    """OpenAI itself, or any compatible service such as DeepSeek, Ollama or vLLM."""

    def __init__(self, model, base_url=None, api_key=None, thinking=THINKING_OFF, max_retries=2):
        import openai

        self.openai = openai
        self.model = model
        base_url = base_url or os.environ.get("OPENAI_BASE_URL")
        # Local servers usually ignore the key, but the SDK insists on having one.
        api_key = api_key or os.environ.get("OPENAI_API_KEY") or ("not-needed" if base_url else None)
        if not api_key:
            raise TranslationFailed(tr("还没有填写 API Key 或接口地址，请在设置里填写。"))
        self.thinking = thinking
        self.base_url = base_url or ""
        self.no_reasoning = set()  # models that turned down the reasoning fields
        self.client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=20.0, max_retries=max_retries)

    def set_model(self, model):
        self.model = model

    def set_thinking(self, thinking):
        self.thinking = thinking

    def _reasoning_fields(self):
        if self.thinking == SERVICE_DEFAULT or self.model in self.no_reasoning:
            return {}
        if self.thinking != THINKING_OFF:
            return {"reasoning_effort": self.thinking}
        if "deepseek.com" in self.base_url:
            return {"extra_body": {"thinking": {"type": "disabled"}}}  # its documented way
        return {"reasoning_effort": "none"}

    def list_models(self):
        """What the service offers. Not every service can say. Raises TranslationUnavailable."""
        try:
            return [{"id": model.id, "name": model.id} for model in self.client.models.list()]
        except self.openai.APIError as e:
            raise TranslationUnavailable(str(e)) from e

    def translate(self, system, text, history, final, should_cancel):
        openai = self.openai
        client = self.client if final else self.client.with_options(timeout=5.0, max_retries=0)
        parts = []
        finish_reason = None
        try:
            fields = self._reasoning_fields()
            messages = [{"role": "system", "content": system}, *conversation(text, history)]
            try:
                stream = client.chat.completions.create(model=self.model, messages=messages, stream=True, **fields)
            except openai.BadRequestError as e:
                if not fields or not _REASONING_REFUSED.search(e.message):
                    raise
                # Better subtitles at the default thinking level than no subtitles at all.
                self.no_reasoning.add(self.model)
                stream = client.chat.completions.create(model=self.model, messages=messages, stream=True)
            for chunk in stream:
                if should_cancel():
                    stream.close()
                    return None
                if chunk.choices:
                    parts.append(chunk.choices[0].delta.content or "")
                    finish_reason = chunk.choices[0].finish_reason or finish_reason
        except openai.AuthenticationError as e:
            raise TranslationFailed(tr("OpenAI 兼容接口的 API Key 无效，请在设置里检查。")) from e
        except openai.NotFoundError as e:
            raise TranslationFailed(tr("找不到模型或接口地址不对：{model}", model=self.model)) from e
        except openai.BadRequestError as e:
            raise TranslationFailed(tr("OpenAI 兼容接口请求无效：{error}", error=e.message)) from e
        except (openai.APIStatusError, openai.APIConnectionError) as e:
            raise TranslationUnavailable(str(e)) from e
        if finish_reason == "content_filter":
            raise TranslationRefused()
        return clean_lines(_THINKING.sub("", "".join(parts)))


class UnconfiguredProvider:
    """Stands in until the settings are filled in, reporting what is missing."""

    def __init__(self, problem):
        self.problem = problem

    def set_model(self, model):
        pass

    def set_thinking(self, thinking):
        pass

    def list_models(self):
        raise TranslationUnavailable(self.problem)

    def translate(self, system, text, history, final, should_cancel):
        raise TranslationFailed(self.problem)


def make_provider(config, keys, max_retries=2):
    """`config` holds provider, claude_model, thinking, openai_model, openai_thinking and
    openai_base_url."""
    try:
        if config["provider"] != "openai":
            return ClaudeProvider(config["claude_model"], config.get("thinking", THINKING_OFF), keys.get("claude"), max_retries)
        if not config["openai_model"]:
            raise TranslationFailed(tr("还没有填写 OpenAI 兼容接口的模型名，请在设置里填写。"))
        return OpenAIProvider(
            config["openai_model"], config["openai_base_url"] or None, keys.get("openai"),
            config.get("openai_thinking", THINKING_OFF), max_retries,
        )
    except TranslationFailed as e:
        return UnconfiguredProvider(str(e))


def is_configured(config, keys, environ=os.environ):
    """Whether translating has what it needs to try, as far as can be told without asking."""
    if config["provider"] == "openai":
        has_access = keys.get("openai") or environ.get("OPENAI_API_KEY") or config["openai_base_url"] or environ.get("OPENAI_BASE_URL")
        return bool(config["openai_model"] and has_access)
    return bool(keys.get("claude") or environ.get("ANTHROPIC_API_KEY") or environ.get("ANTHROPIC_AUTH_TOKEN"))


def default_model(models):
    """The newest Haiku, the best fit for subtitles, or else the newest model of all."""
    return next((m["id"] for m in models if "haiku" in m["id"]), models[0]["id"] if models else None)
