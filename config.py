#!/usr/bin/env python
# -*- coding: utf-8 -*-

########################################################################
# config.py: Central configuration for reply-writer
#
#  Description:
#  This module collects every runtime setting of reply-writer in a
#  single place. All settings are read from environment variables
#  (optionally loaded from a local .env file), so that the same code
#  base runs unchanged on a workstation and on a server behind Apache.
#
#  The settings are provider neutral. Using the openai package as a
#  client does not imply using the OpenAI service. No service is selected
#  by default when the endpoint setting is blank. The backend, the token,
#  the base URL and the model are required and have no defaults. Failing
#  to start is preferable to sending a private message to an endpoint
#  that was not explicitly configured.
#
#  The module exposes the dataclass Config, load_config() which builds
#  a Config from os.environ, and validate_generation_config() which
#  rejects a configuration without valid settings for an API endpoint.
#  The split exists so that 'cli.py --version' and the test suite run without a
#  token, while every path that reaches the API passes the second
#  stage. Nothing here performs network access or touches the file
#  system beyond reading .env. The API token never reaches __repr__.
#
#  Author: id774 (More info: https://id774.net)
#  Source Code: https://github.com/id774/reply-writer
#  License: The GPL version 3, or LGPL version 3 (Dual License).
#  Contact: idnanashi@gmail.com
#
#  Requirements:
#  - Python Version: 3.9 or later
#  - python-dotenv
#
#  Environment Variables:
#  - GENERATION_BACKEND
#      Wire protocol of the endpoint. Required. 'openai-compatible' is
#      the only value this version accepts. An unknown one is refused
#      rather than coerced to a supported backend.
#  - GENERATION_API_TOKEN
#      API key or Bearer token of the endpoint. Required.
#  - GENERATION_BASE_URL
#      Base URL of the endpoint, including the version path and without
#      the resource name. Required, and https only, so that no message
#      ever leaves for an endpoint nobody named.
#      Any whitespace in the original value, including at either end, is
#      rejected.
#  - GENERATION_MODEL
#      Model used for generation. Required. No default is shipped,
#      because the available models differ per endpoint.
#  - GENERATION_RESPONSE_MODE
#      Select how to request a structured response. 'json-object' sends
#      response_format, and 'prompt-json' requests it only in the prompt.
#      Defaults to prompt-json.
#  - GENERATION_TIMEOUT
#      HTTP timeout, in seconds, handed to the SDK client. Defaults to
#      120. It bounds each connect, write, read and pool wait separately.
#      The read wait is the time between chunks of the answer, so it is
#      not a limit on the whole request or on the whole generation, and
#      SDK retries and backoff add to the total. Raising it means
#      revisiting the gunicorn and Apache timeouts, which are different
#      kinds of timeout and do not make one exact deadline.
#  - GENERATION_MAX_RETRIES
#      Retries left to the SDK. Defaults to 0, so that one action by
#      the person costs one request.
#  - GENERATION_TEMPERATURE
#      Sent only when set, so that models that reject this parameter can be used.
#  - GENERATION_OUTPUT_TOKEN_PARAMETER
#      Request field that carries MAX_OUTPUT_TOKENS. Accepted values
#      are 'max_tokens' and 'max_completion_tokens'. Defaults to
#      max_tokens for compatibility with existing deployments.
#  - MAX_OUTPUT_TOKENS
#      Upper bound of one response. Defaults to 2000.
#  - MAX_INPUT_CHARS
#      Upper bound of the received message field. Defaults to 8000.
#  - MAX_POLICY_CHARS
#      Upper bound of the direction field, which the documents call the
#      direction and this setting calls the reply policy. Defaults to
#      2000.
#  - PROMPT_DIR
#      Directory holding the prompt files. Defaults to 'prompts'.
#  - LOG_LEVEL
#      Level of the application log. Defaults to INFO. An unknown level
#      name is accepted and logging uses INFO.
#  - PORT
#      Port of the Flask development server and the Procfile gunicorn
#      command. Defaults to 8091. The systemd example binds its port
#      explicitly instead of reading this setting.
#
#  Version History:
#  v1.5 2026-11-09
#       Rejected raw base URL whitespace and parsed integer settings exactly.
#  v1.4 2026-09-21
#       Refused embedded whitespace anywhere in generation base URLs.
#  v1.3 2026-09-12
#       Added explicit selection of the output-token request parameter.
#  v1.2 2026-09-09
#       Refused malformed endpoint hosts and ports before generation.
#  v1.1 2026-09-06
#       Normalized CLI overrides and centralized --timeout validation.
#  v1.0 2026-08-10
#       Initial release.
#
########################################################################

import math
import os
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional
from urllib.parse import urlsplit

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

# This version supports the following wire protocols. To add a backend,
# write a provider module and name it here and in reply_writer/providers.
GENERATION_BACKENDS = ("openai-compatible",)

# These modes determine how to request a structured response. There is no
# 'auto' mode because trying one mode and retrying with the other would
# turn one generation into two requests and obscure which mode was used.
RESPONSE_MODES = ("json-object", "prompt-json")

# GENERATION_OUTPUT_TOKEN_PARAMETER selects the request field that carries
# MAX_OUTPUT_TOKENS. There is no 'auto': the field is a wire-compatibility
# choice, not a capability the code infers from a model or an endpoint.
OUTPUT_TOKEN_PARAMETERS = ("max_tokens", "max_completion_tokens")

# Resource path the SDK appends itself. A base URL carrying it would
# produce '/chat/completions/chat/completions' at the first request.
RESOURCE_SUFFIX = "/chat/completions"

BASE_URL_SHAPE_ERROR = (
    "GENERATION_BASE_URL must be an absolute https URL with a valid host "
    "and port."
)


class ConfigError(ValueError):
    """ Raised when a setting is missing or malformed. """


@dataclass
class Config:
    """ Runtime settings of reply-writer. """

    generation_backend: str = ""
    generation_api_token: str = field(repr=False, default="")
    generation_base_url: str = ""
    generation_model: str = ""
    generation_response_mode: str = "prompt-json"
    generation_timeout: float = 120.0
    generation_max_retries: int = 0
    generation_temperature: Optional[float] = None
    generation_output_token_parameter: str = "max_tokens"
    max_output_tokens: int = 2000
    max_input_chars: int = 8000
    max_policy_chars: int = 2000
    prompt_dir: str = "prompts"
    log_level: str = "INFO"
    port: int = 8091

    @property
    def endpoint_host(self) -> str:
        """ Return the host of the base URL, for the log. """
        return urlsplit(self.generation_base_url).hostname or ""


def _normalize_text(raw: str, default: str) -> str:
    """
    Strip a text value and fall back to the default when it is blank.

    Shared by _text() and the CLI overrides below, so a setting means
    the same thing whether it is read from the environment or given
    explicitly on the command line.
    """
    value = raw.strip()
    return value if value else default


def _text(name: str, default: str) -> str:
    """ Read a setting and fall back to the default when it is blank. """
    return _normalize_text(os.environ.get(name, ""), default)


def _number(name: str, default: float) -> float:
    """ Read a numeric setting, keeping the default on a blank value. """
    raw = _text(name, "")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(
            "{0} must be a number. The supplied value is '{1}'.".format(
                name, raw))
    # 'nan' and 'inf' are numbers float() accepts and no setting can
    # use: a comparison against nan is false whichever way it is
    # written, so a limit checked below would pass one through to the
    # SDK, and an infinite value cannot become the integer a whole
    # setting needs. Refusing both here names the setting at fault
    # instead of failing later as a bare arithmetic error.
    if not math.isfinite(value):
        raise ConfigError(
            "{0} is '{1}'. It must be a finite number.".format(name, raw))
    return value


def _whole(name: str, default: int, minimum: int) -> int:
    """ Read a whole number and refuse one below the given minimum. """
    raw = _text(name, "")
    value = _number(name, float(default))
    if raw:
        # Judged on the original text, so that a value a float would
        # round onto an integer is refused and a large integer is kept.
        exact = Decimal(raw)
        if exact != exact.to_integral_value():
            raise ConfigError(
                "{0} is '{1}'. It must be a whole number.".format(name, raw))
        whole = int(exact)
    else:
        whole = int(value)
    if whole < minimum:
        expected = ("zero or a positive integer" if minimum == 0
                    else "an integer of {0} or more".format(minimum))
        raise ConfigError(
            "{0} is {1}. It must be {2}.".format(name, raw, expected))
    return whole


def _validate_timeout(value: float, raw) -> float:
    """
    Refuse a GENERATION_TIMEOUT value that is not finite and positive.

    This is the one rule GENERATION_TIMEOUT is held to, whether the
    value was read from the environment by load_config() or given
    explicitly through the --timeout override, so cli.py does not keep
    a second copy of it.
    """
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(
            "GENERATION_TIMEOUT is {0}. It must be a positive number.".format(
                raw))
    return value


def load_config() -> Config:
    """ Build a Config from the environment and an optional .env file. """
    if load_dotenv is not None:
        load_dotenv()

    # Read through _number so that a bad value is refused with the same
    # message as every other numeric setting, not a bare float() error.
    temperature_raw = _text("GENERATION_TEMPERATURE", "")
    temperature = (_number("GENERATION_TEMPERATURE", 0.0)
                   if temperature_raw else None)

    response_mode = _text("GENERATION_RESPONSE_MODE", "prompt-json")
    if response_mode not in RESPONSE_MODES:
        raise ConfigError(
            "GENERATION_RESPONSE_MODE is '{0}'. It must be one of the "
            "following values: {1}.".format(
                response_mode, ", ".join(RESPONSE_MODES)))

    timeout = _validate_timeout(_number("GENERATION_TIMEOUT", 120.0),
                                _text("GENERATION_TIMEOUT", ""))

    output_token_parameter = _text(
        "GENERATION_OUTPUT_TOKEN_PARAMETER", "max_tokens")
    if output_token_parameter not in OUTPUT_TOKEN_PARAMETERS:
        raise ConfigError(
            "GENERATION_OUTPUT_TOKEN_PARAMETER is '{0}'. It must be one of "
            "the following values: {1}.".format(
                output_token_parameter,
                ", ".join(OUTPUT_TOKEN_PARAMETERS),
            ))

    port = _whole("PORT", 8091, 1)
    if port > 65535:
        raise ConfigError(
            "PORT is {0}. It must be an integer from 1 to 65535.".format(port))

    return Config(
        generation_backend=_text("GENERATION_BACKEND", ""),
        generation_api_token=_text("GENERATION_API_TOKEN", ""),
        generation_base_url=os.environ.get("GENERATION_BASE_URL", ""),
        generation_model=_text("GENERATION_MODEL", ""),
        generation_response_mode=response_mode,
        generation_timeout=timeout,
        generation_max_retries=_whole("GENERATION_MAX_RETRIES", 0, 0),
        generation_temperature=temperature,
        generation_output_token_parameter=output_token_parameter,
        max_output_tokens=_whole("MAX_OUTPUT_TOKENS", 2000, 1),
        max_input_chars=_whole("MAX_INPUT_CHARS", 8000, 1),
        max_policy_chars=_whole("MAX_POLICY_CHARS", 2000, 1),
        prompt_dir=_text("PROMPT_DIR", "prompts"),
        log_level=_text("LOG_LEVEL", "INFO").upper(),
        port=port,
    )


def override_model(config: Config, raw_value: str) -> None:
    """
    Apply an explicit --model override, in place.

    raw_value receives the blank-is-unset rule GENERATION_MODEL itself
    follows, so a blank or whitespace-only override does not stand in
    as a model name: it leaves generation_model unset, and
    validate_generation_config() refuses it as a missing setting.
    """
    config.generation_model = _normalize_text(raw_value, "")


def override_prompt_dir(config: Config, raw_value: str) -> None:
    """
    Apply an explicit --prompt-dir override, in place.

    raw_value receives the same blank-is-unset rule PROMPT_DIR itself
    follows, so a blank or whitespace-only override falls back to the
    documented default instead of reaching prompt loading as a path
    made only of whitespace.
    """
    config.prompt_dir = _normalize_text(raw_value, "prompts")


def override_timeout(config: Config, raw_value: float) -> None:
    """
    Apply an explicit --timeout override, in place.

    raw_value has already passed argparse's own float() conversion.
    This holds it to the one rule GENERATION_TIMEOUT is validated by.
    """
    config.generation_timeout = _validate_timeout(raw_value, raw_value)


def _validate_base_url(url: str) -> None:
    """ Refuse a base URL that cannot be addressed safely or at all. """
    if not url:
        raise ConfigError("GENERATION_BASE_URL is required.")

    # Checked against the whole URL, and before it is split apart, so
    # that whitespace embedded anywhere in it is refused, not only
    # inside the hostname: urlsplit() does not itself refuse a space in
    # the path or elsewhere, and the SDK would otherwise send it as is.
    if any(character.isspace() for character in url):
        raise ConfigError(BASE_URL_SHAPE_ERROR)

    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise ConfigError(BASE_URL_SHAPE_ERROR)

    if parts.scheme == "http":
        raise ConfigError("GENERATION_BASE_URL must use https.")
    if (parts.scheme != "https" or not parts.netloc or not hostname
            or (port is not None and port < 1)):
        raise ConfigError(BASE_URL_SHAPE_ERROR)
    if "@" in parts.netloc:
        raise ConfigError(
            "GENERATION_BASE_URL must not carry user information.")
    if parts.query or parts.fragment:
        raise ConfigError(
            "GENERATION_BASE_URL must not carry a query or a fragment.")
    if parts.path.rstrip("/").endswith(RESOURCE_SUFFIX):
        raise ConfigError(
            "GENERATION_BASE_URL must not end with {0}. The SDK appends "
            "the resource path itself.".format(RESOURCE_SUFFIX))


def validate_generation_config(config: Config) -> None:
    """
    Refuse a configuration that cannot address a generation endpoint.

    This runs before any request, at process start and before a CLI
    subcommand, so that a misconfiguration surfaces as a message naming
    the setting rather than as an authentication failure once a message
    has already been typed. No message carries a secret: a token is
    reported as present or absent and never quoted.
    """
    if not config.generation_backend:
        raise ConfigError(
            "GENERATION_BACKEND is required. Specify a supported value: "
            "{0}.".format(
                ", ".join(GENERATION_BACKENDS)))
    if config.generation_backend not in GENERATION_BACKENDS:
        raise ConfigError(
            "GENERATION_BACKEND is '{0}'. Specify a supported value: "
            "{1}.".format(
                config.generation_backend, ", ".join(GENERATION_BACKENDS)))

    if not config.generation_api_token:
        raise ConfigError("GENERATION_API_TOKEN is required.")
    if any(character.isspace() for character in config.generation_api_token):
        # The token travels in an Authorization header, which cannot
        # carry a line break. The value itself stays out of the message.
        raise ConfigError(
            "GENERATION_API_TOKEN must not contain whitespace or a line "
            "break.")

    _validate_base_url(config.generation_base_url)

    if not config.generation_model:
        raise ConfigError("GENERATION_MODEL is required.")
