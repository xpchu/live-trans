"""The translation services: Claude, and anything that speaks the OpenAI API."""
import os
import re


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


class ClaudeProvider:
    def __init__(self, model, effort="low", api_key=None):
        import anthropic

        self.anthropic = anthropic
        self.effort = effort
        self.set_model(model)
        # Without a key of its own, the SDK reads ANTHROPIC_API_KEY.
        self.client = anthropic.Anthropic(api_key=api_key, timeout=20.0, max_retries=2)

    def set_model(self, model):
        self.model = model
        self.request = {"model": model, "output_config": {"effort": self.effort}}
        if "haiku" in model:
            # Haiku has no server-side refusal fallback, and thinking would only add latency.
            self.request["thinking"] = {"type": "disabled"}
        else:
            self.request["betas"] = ["server-side-fallback-2026-07-01"]
            self.request["fallbacks"] = "default"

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
                **self.request,
            ) as stream:
                for _ in stream.text_stream:
                    if should_cancel():
                        return None
                message = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise TranslationFailed("Claude API Key 无效，请在设置里检查。") from e
        except TypeError as e:
            # With no credentials configured at all, the SDK raises TypeError.
            if "authentication" not in str(e):
                raise
            raise TranslationFailed("还没有填写 Claude API Key，请在设置里填写。") from e
        except anthropic.NotFoundError as e:
            raise TranslationFailed(f"找不到 Claude 模型：{self.model}") from e
        except anthropic.BadRequestError as e:
            raise TranslationFailed(f"Claude API 请求无效：{e.message}") from e
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            raise TranslationUnavailable(str(e)) from e
        if message.stop_reason == "refusal":
            raise TranslationRefused()
        return extract_text(message)


# Reasoning models on OpenAI-compatible servers often put their reasoning in the text.
_THINKING = re.compile(r"<think>.*?(</think>|$)", re.DOTALL)


class OpenAIProvider:
    """OpenAI itself, or any compatible service such as DeepSeek, Ollama or vLLM."""

    def __init__(self, model, base_url=None, api_key=None):
        import openai

        self.openai = openai
        self.model = model
        base_url = base_url or os.environ.get("OPENAI_BASE_URL")
        # Local servers usually ignore the key, but the SDK insists on having one.
        api_key = api_key or os.environ.get("OPENAI_API_KEY") or ("not-needed" if base_url else None)
        if not api_key:
            raise TranslationFailed("还没有填写 API Key 或接口地址，请在设置里填写。")
        self.client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=20.0, max_retries=2)

    def set_model(self, model):
        self.model = model

    def translate(self, system, text, history, final, should_cancel):
        openai = self.openai
        client = self.client if final else self.client.with_options(timeout=5.0, max_retries=0)
        parts = []
        finish_reason = None
        try:
            stream = client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, *conversation(text, history)],
                stream=True,
            )
            for chunk in stream:
                if should_cancel():
                    stream.close()
                    return None
                if chunk.choices:
                    parts.append(chunk.choices[0].delta.content or "")
                    finish_reason = chunk.choices[0].finish_reason or finish_reason
        except openai.AuthenticationError as e:
            raise TranslationFailed("OpenAI 兼容接口的 API Key 无效，请在设置里检查。") from e
        except openai.NotFoundError as e:
            raise TranslationFailed(f"找不到模型或接口地址不对：{self.model}") from e
        except openai.BadRequestError as e:
            raise TranslationFailed(f"OpenAI 兼容接口请求无效：{e.message}") from e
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

    def translate(self, system, text, history, final, should_cancel):
        raise TranslationFailed(self.problem)


def make_provider(config, effort, keys):
    """`config` holds provider, claude_model, openai_model and openai_base_url."""
    try:
        if config["provider"] != "openai":
            return ClaudeProvider(config["claude_model"], effort, keys.get("claude"))
        if not config["openai_model"]:
            raise TranslationFailed("还没有填写 OpenAI 兼容接口的模型名，请在设置里填写。")
        return OpenAIProvider(config["openai_model"], config["openai_base_url"] or None, keys.get("openai"))
    except TranslationFailed as e:
        return UnconfiguredProvider(str(e))


def is_configured(config, keys, environ=os.environ):
    """Whether translating has what it needs to try, as far as can be told without asking."""
    if config["provider"] == "openai":
        has_access = keys.get("openai") or environ.get("OPENAI_API_KEY") or config["openai_base_url"] or environ.get("OPENAI_BASE_URL")
        return bool(config["openai_model"] and has_access)
    return bool(keys.get("claude") or environ.get("ANTHROPIC_API_KEY") or environ.get("ANTHROPIC_AUTH_TOKEN"))
