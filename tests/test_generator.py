#!/usr/bin/env python
# -*- coding: utf-8 -*-

########################################################################
# tests/test_generator.py: Tests for reply_writer/generator.py
#
#  Description:
#  This test suite covers the generation core: the refusals it makes
#  before a request is made, the one request it makes, and the
#  reading of the structured answer that comes back.
#
#  No request is made. The provider is replaced by a stub that records
#  what it was handed and returns a prepared answer, which is also what
#  keeps the suite honest about the layering: the core is exercised
#  with no SDK installed and no endpoint configured.
#
#  Two cases here guard an invariant rather than a feature. One is that
#  an answer is never taken apart by heuristic: an object buried in
#  prose is refused instead of being cut out, because that is the path
#  by which a remark from the model becomes part of a reply somebody
#  sends. The other is that nothing entered and nothing generated
#  reaches the log, at any level.
#
#  Author: id774 (More info: https://id774.net)
#  Source Code: https://github.com/id774/reply-writer
#  License: The GPL version 3, or LGPL version 3 (Dual License).
#  Contact: idnanashi@gmail.com
#
#  Running the tests:
#  Run the whole suite from the repository root:
#      python -m unittest discover -s tests
#  Run this module alone:
#      python -m unittest tests.test_generator
#
#  Test Cases:
#    - Refuse an empty message before a request is made.
#    - Refuse a message longer than MAX_INPUT_CHARS.
#    - Refuse a direction longer than MAX_POLICY_CHARS.
#    - Refuse a user prompt breaking the placeholder contract without
#      making a request.
#    - Accept a message with no direction.
#    - Carry the direction through to the prompt layer.
#    - Make exactly one request for one generation.
#    - Make exactly one request when a local boundary retry is needed.
#    - Carry the request id down to the provider.
#    - Read a reply that carries a subject.
#    - Read a reply that carries none, from null and from an absent field.
#    - Refuse a subject that is neither a string nor null.
#    - Clean the reply body through the formatter.
#    - Refuse an answer that is not JSON.
#    - Refuse an answer that is JSON but not an object.
#    - Refuse NaN, Infinity and -Infinity wherever they occur, including
#      nested, while still accepting a standard JSON extra field.
#    - Refuse an answer with no body, and one whose body is blank.
#    - Refuse an answer whose body is not a string.
#    - Unwrap a fenced object under prompt-json.
#    - Unwrap a fenced object whose reply speaks of a fence.
#    - Refuse a body that is empty once its markup is removed.
#    - Refuse an object buried in prose rather than cut it out.
#    - Refuse a fenced object under json-object mode.
#    - Report the model the answer named.
#    - Let an upstream failure through unchanged.
#    - Import the whole core with no web framework available.
#    - Write no message, direction or reply to the log.
#    - Count a supplementary character as two, in the message and the
#      direction, matching a browser textarea's value.length.
#    - Count CRLF and a lone CR each as the one LF a textarea normalizes
#      a line ending to.
#    - Carry a sanitized diagnostic on a refused answer instead of
#      logging it, and keep the answer itself out of that diagnostic.
#
#  Requirements:
#  - Python Version: 3.9 or later
#  - Standard library only (the provider is stubbed, the SDK unused)
#
#  Version History:
#  v1.1 2026-09-21
#       Covered textarea-equivalent limits, safe invalid-answer diagnostics
#       and rejection of non-standard JSON constants.
#  v1.0 2026-08-10
#       Initial release.
#
########################################################################

import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from config import Config
from reply_writer.errors import (DirectionTooLongError, EmptyInputError,
                                 InputTooLongError, InternalError,
                                 InvalidResponseError, UpstreamTimeoutError)
from reply_writer.generator import generate_reply, validate_input
from reply_writer.providers import CompletionResult

# Invented material. No real correspondence is used as test data.
MESSAGE = "打ち合わせの候補日をお送りします。ご都合はいかがでしょうか。"
DIRECTION = "二番目の候補で受けること。"
REPLY = "ご連絡ありがとうございます。\n\n二番目の候補でお願いいたします。"
SUBJECT = "Re: 打ち合わせの候補日"

# An invented boundary identifier, in the same shape secrets.token_hex(16)
# returns. It is not derived from any real request.
BOUNDARY_ID = "0123456789abcdef0123456789abcdef"
COLLIDING_BOUNDARY_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

DIRECTION_LABEL = "DIRECTION FROM THE PERSON WRITING THE REPLY"
MESSAGE_LABEL = "MESSAGE TO REPLY TO"


def framed(label, text, boundary_id=BOUNDARY_ID):
    """ Return the framed form the prompt layer wraps input in. """
    return (
        "===== BEGIN {0} {1} =====\n{2}\n"
        "===== END {0} {1} ====="
    ).format(label, boundary_id, text)


class StubProvider:
    """ A provider that records one call and returns a prepared answer. """

    def __init__(self, content, model="answering-model"):
        self.content = content
        self.model = model
        self.calls = []

    def complete(self, messages, config, request_id=""):
        """ Record the call and return the prepared answer. """
        self.calls.append({"messages": messages, "config": config,
                           "request_id": request_id})
        return CompletionResult(content=self.content, model=self.model)


class GeneratorTestCase(unittest.TestCase):
    """ Shared prompt directory, configuration and provider stubbing. """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.write("system.md", "POLICY")
        self.write("user.md", "D:{{direction}} M:{{message}}")

        self.config = Config(
            generation_backend="openai-compatible",
            generation_api_token="test-token",
            generation_base_url="https://api.example.test/v1",
            generation_model="configured-model",
            prompt_dir=self.directory.name,
        )

    def write(self, name, text):
        """ Write one prompt file into the temporary directory. """
        with open(os.path.join(self.directory.name, name), "w",
                  encoding="utf-8") as handle:
            handle.write(text)

    def answer(self, **fields):
        """ Return an answer carrying the given JSON fields. """
        return json.dumps(fields, ensure_ascii=False)

    def generate(self, content=None, message=MESSAGE, direction="",
                 request_id="", provider=None, **overrides):
        """ Generate one reply against a stubbed provider. """
        if provider is None:
            provider = StubProvider(
                content if content is not None
                else self.answer(subject=None, body=REPLY))
        self.provider = provider

        config = self.config
        for name, value in overrides.items():
            setattr(config, name, value)

        with mock.patch("reply_writer.generator.build_provider",
                        return_value=provider):
            return generate_reply(message, direction, config, request_id)


class InputValidationTest(GeneratorTestCase):
    """ Cover the refusals made before a request is sent. """

    def test_refuses_an_empty_message(self):
        """ Refuse an empty message without calling the provider. """
        provider = StubProvider("unused")
        for message in ("", "   ", "\n\n"):
            with self.assertRaises(EmptyInputError):
                self.generate(message=message, provider=provider)
        self.assertEqual(provider.calls, [])

    def test_refuses_a_message_that_is_too_long(self):
        """ Refuse a message beyond MAX_INPUT_CHARS, naming the limit. """
        provider = StubProvider("unused")
        with self.assertRaises(InputTooLongError) as refusal:
            self.generate(message="あ" * 21, provider=provider,
                          max_input_chars=20)
        self.assertIn("20", refusal.exception.user_message)
        self.assertEqual(provider.calls, [])

    def test_refuses_a_direction_that_is_too_long(self):
        """ Refuse a direction beyond MAX_POLICY_CHARS. """
        provider = StubProvider("unused")
        with self.assertRaises(DirectionTooLongError) as refusal:
            self.generate(direction="い" * 11, provider=provider,
                          max_policy_chars=10)
        self.assertIn("10", refusal.exception.user_message)
        self.assertEqual(provider.calls, [])

    def test_refuses_a_broken_user_prompt_before_a_request_is_spent(self):
        """ Refuse a user prompt missing a required placeholder, unspent. """
        self.write("user.md", "M:{{message}}")
        provider = StubProvider("unused")
        with self.assertRaises(InternalError):
            self.generate(provider=provider)
        self.assertEqual(provider.calls, [])


class TextareaLengthTest(unittest.TestCase):
    """
    Cover the browser-textarea length the limits are enforced through.

    A browser counts value.length in UTF-16 code units: a character
    above the Basic Multilingual Plane counts as the two code units of
    its surrogate pair, and every line ending a textarea can hold, CRLF
    included, normalizes to the one LF it counts as one of. The server
    side limit has to agree with what the person watching the counter
    on the screen sees, or a message the counter accepted could still
    be refused once it reaches the server. validate_input() is
    exercised directly, so these cases pin the count on its own,
    without depending on a provider or a prompt directory.
    """

    def config(self, **overrides):
        """ Return a configuration usable by validate_input() alone. """
        values = {"max_input_chars": 8000, "max_policy_chars": 2000}
        values.update(overrides)
        return Config(**values)

    def test_a_supplementary_character_counts_as_two(self):
        """ Count one character above the BMP as two, as value.length does. """
        # U+1F600, one Unicode character represented in JavaScript as a
        # two-unit surrogate pair.
        message = "😀"
        validate_input(message, "", self.config(max_input_chars=2))
        with self.assertRaises(InputTooLongError):
            validate_input(message, "", self.config(max_input_chars=1))

    def test_a_supplementary_character_in_the_direction_counts_as_two(self):
        """ Apply the same surrogate-pair count to the direction field. """
        direction = "😀"
        validate_input(MESSAGE, direction, self.config(max_policy_chars=2))
        with self.assertRaises(DirectionTooLongError):
            validate_input(MESSAGE, direction,
                           self.config(max_policy_chars=1))

    def test_a_crlf_line_ending_counts_as_one_character(self):
        """ Count CRLF as the one LF a textarea normalizes it to. """
        validate_input("a\r\nb", "", self.config(max_input_chars=3))
        with self.assertRaises(InputTooLongError):
            validate_input("a\r\nb", "", self.config(max_input_chars=2))

    def test_a_lone_cr_line_ending_counts_as_one_character(self):
        """ Count a lone CR as the one LF a textarea normalizes it to. """
        validate_input("a\rb", "", self.config(max_input_chars=3))
        with self.assertRaises(InputTooLongError):
            validate_input("a\rb", "", self.config(max_input_chars=2))

    def test_ordinary_ascii_and_japanese_text_is_unaffected(self):
        """ Count an ordinary BMP character once, as before this change. """
        validate_input("あ" * 20, "", self.config(max_input_chars=20))
        with self.assertRaises(InputTooLongError):
            validate_input("あ" * 21, "", self.config(max_input_chars=20))


class GenerationTest(GeneratorTestCase):
    """ Cover one generation from the input to the draft. """

    def test_generates_without_a_direction(self):
        """ Generate a draft when no direction was given. """
        with mock.patch("reply_writer.prompts.secrets.token_hex",
                        return_value=BOUNDARY_ID):
            draft = self.generate(direction="")
        self.assertEqual(draft.body, REPLY)
        self.assertEqual(
            self.provider.calls[0]["messages"][1]["content"],
            "D:{0} M:{1}".format(
                framed(DIRECTION_LABEL, ""),
                framed(MESSAGE_LABEL, MESSAGE),
            ))

    def test_carries_the_direction_to_the_prompt(self):
        """ Hand the direction to the prompt layer where there is one. """
        with mock.patch("reply_writer.prompts.secrets.token_hex",
                        return_value=BOUNDARY_ID):
            self.generate(direction=DIRECTION)
        self.assertEqual(
            self.provider.calls[0]["messages"][1]["content"],
            "D:{0} M:{1}".format(
                framed(DIRECTION_LABEL, DIRECTION),
                framed(MESSAGE_LABEL, MESSAGE),
            ))

    def test_spends_one_request(self):
        """ Make exactly one request for one generation. """
        self.generate()
        self.assertEqual(len(self.provider.calls), 1)

    def test_carries_the_request_id_to_the_provider(self):
        """ Let one generation be followed through the log by its id. """
        self.generate(request_id="abcd1234")
        self.assertEqual(self.provider.calls[0]["request_id"], "abcd1234")

    def test_reads_a_reply_with_a_subject(self):
        """ Keep a subject in its own field, apart from the body. """
        draft = self.generate(self.answer(subject=SUBJECT, body=REPLY))
        self.assertEqual(draft.subject, SUBJECT)
        self.assertEqual(draft.body, REPLY)
        self.assertNotIn(SUBJECT, draft.body)

    def test_reads_a_reply_without_a_subject(self):
        """ Read a null and an absent subject as no subject at all. """
        self.assertIsNone(self.generate(self.answer(subject=None,
                                                    body=REPLY)).subject)
        self.assertIsNone(self.generate(self.answer(body=REPLY)).subject)
        self.assertIsNone(self.generate(self.answer(subject="  ",
                                                    body=REPLY)).subject)

    def test_cleans_the_body_through_the_formatter(self):
        """ Clean the body mechanically before it reaches a screen. """
        draft = self.generate(self.answer(body="  one\r\n\n\n\ntwo  "))
        self.assertEqual(draft.body, "one\n\ntwo")

    def test_reports_the_model_the_answer_named(self):
        """ Report the model that answered, not only the one asked. """
        self.assertEqual(self.generate().model, "answering-model")
        self.assertEqual(
            self.generate(provider=StubProvider(
                self.answer(body=REPLY), model="")).model, "configured-model")

    def test_generated_at_is_recorded(self):
        """ Stamp the draft with the time it was generated. """
        self.assertTrue(self.generate().generated_at)

    def test_boundary_collision_still_spends_one_provider_request(self):
        """
        Retry a colliding boundary locally, without a second request.

        A boundary identifier that collides with the input is
        discarded and replaced locally, before the provider is ever
        called. That local retry must not turn into a second provider
        request: one generation still makes exactly one request.
        """
        message = "message " + COLLIDING_BOUNDARY_ID
        with mock.patch(
                "reply_writer.prompts.secrets.token_hex",
                side_effect=[COLLIDING_BOUNDARY_ID, BOUNDARY_ID]) as token_hex:
            draft = self.generate(message=message, direction=DIRECTION)
        self.assertEqual(draft.body, REPLY)
        self.assertEqual(token_hex.call_count, 2)
        self.assertEqual(len(self.provider.calls), 1)


class InvalidAnswerTest(GeneratorTestCase):
    """ Cover the refusal of an answer that did not keep the contract. """

    def refuse(self, content, diagnostic, **overrides):
        """
        Assert that the given answer is refused, with a safe diagnostic.

        The generator no longer logs the refusal itself: it raises
        InvalidResponseError carrying a sanitized diagnostic, and the
        entry point that owns the failure log is the one that records
        it. This asserts the diagnostic is the expected one and that it
        never carries the answer that was refused.
        """
        with self.assertRaises(InvalidResponseError) as raised:
            self.generate(content, **overrides)
        self.assertIn(diagnostic, raised.exception.diagnostic)
        self.assertNotIn(REPLY, raised.exception.diagnostic)
        return raised.exception

    def test_refuses_an_answer_that_is_not_json(self):
        """ Refuse prose where an object was asked for. """
        self.refuse("ご連絡ありがとうございます。",
                    "The response could not be parsed as JSON.")

    def test_refuses_excessively_nested_json_as_invalid_response(self):
        """ Classify a RecursionError from deep nesting as unreadable JSON. """
        # Beyond the interpreter's recursion limit, and deep enough to
        # exhaust the C decoder's own limit on newer interpreters too.
        depth = max(sys.getrecursionlimit() + 100, 100000)
        content = "[" * depth + "0" + "]" * depth
        error = self.refuse(content,
                            "The response could not be parsed as JSON.")
        self.assertEqual(error.status_code, 502)
        self.assertEqual(error.diagnostic,
                         "The response could not be parsed as JSON.")
        self.assertNotIn("[[[", error.diagnostic)
        self.assertNotIn("recursion", error.diagnostic.lower())
        self.assertEqual(len(self.provider.calls), 1)

    def test_refuses_json_that_is_not_an_object(self):
        """ Refuse a list or a bare string. """
        self.refuse('["a", "b"]',
                    "The response contains valid JSON but is not a JSON "
                    "object.")
        self.refuse('"a reply"',
                    "The response contains valid JSON but is not a JSON "
                    "object.")

    def test_refuses_nonstandard_json_constants(self):
        """
        Refuse NaN, Infinity and -Infinity, which are not standard JSON.

        json.loads() accepts these by default. Each is placed in a field
        the application does not read, so the refusal is proven to come
        from the document as a whole failing strict JSON parsing, not
        from a type check on 'body' or 'subject' happening to reject it.
        """
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                content = (
                    '{{"subject": null, "body": "reply", "extra": {0}}}'
                ).format(constant)
                error = self.refuse(
                    content, "The response could not be parsed as JSON.")
                self.assertNotIn(constant, error.diagnostic)

    def test_refuses_a_nonstandard_json_constant_when_nested(self):
        """ Refuse a non-standard constant however deep it is nested. """
        content = (
            '{"subject": null, "body": "reply", "meta": {"score": NaN}}'
        )
        self.refuse(content, "The response could not be parsed as JSON.")

    def test_keeps_accepting_standard_json_extra_fields(self):
        """
        Accept an unknown but standard JSON field, unlike a non-standard one.

        This is what keeps the constant rejection from becoming a field
        whitelist: an extra field is tolerated as long as the document as
        a whole is standard JSON.
        """
        content = '{"subject": null, "body": "reply", "extra": 1.5}'
        draft = self.generate(content)
        self.assertEqual(draft.body, "reply")

    def test_refuses_an_answer_with_no_body(self):
        """ Refuse an answer missing the one required field. """
        self.refuse(self.answer(subject=SUBJECT),
                    "The response does not contain a usable body.")

    def test_refuses_a_blank_body(self):
        """ Refuse a body that carries no reply. """
        self.refuse(self.answer(subject=None, body="   "),
                    "The response does not contain a usable body.")

    def test_refuses_a_body_that_is_not_a_string(self):
        """ Refuse a body of the wrong type rather than coerce it. """
        self.refuse(self.answer(subject=None, body=["a"]),
                    "The response does not contain a usable body.")

    def test_refuses_a_subject_that_is_neither_a_string_nor_null(self):
        """ Refuse a subject of the wrong type rather than coerce it. """
        self.refuse(self.answer(subject=["Re:"], body=REPLY),
                    "The subject field in the response must be a string "
                    "or null.")

    def test_unwraps_a_fenced_object_under_prompt_json(self):
        """ Accept a whole answer wrapped in one fence in that mode. """
        fenced = "```json\n{0}\n```".format(self.answer(body=REPLY))
        draft = self.generate(fenced,
                              generation_response_mode="prompt-json")
        self.assertEqual(draft.body, REPLY)

    def test_unwraps_a_fenced_object_whose_reply_speaks_of_a_fence(self):
        """
        Read the object even where the reply mentions a fence.

        The answer is one JSON object, and a string in it holds no line
        break, so those characters inside the reply sit in the middle
        of a line and open no block. Refusing the answer on the
        characters alone would throw away a reply for what it says.
        """
        reply = "コードは ``` で囲んでお送りください。"
        fenced = "```json\n{0}\n```".format(
            self.answer(subject=None, body=reply))
        draft = self.generate(fenced,
                              generation_response_mode="prompt-json")
        self.assertEqual(draft.body, reply)

    def test_refuses_a_body_that_is_empty_once_cleaned(self):
        """
        Refuse a body holding nothing but the markup around it.

        A body of two fence lines passes the check for a blank field
        and leaves nothing behind once the fence is removed. An empty
        draft on the screen reads as a fault of the screen, so the
        answer is refused instead.
        """
        self.refuse(self.answer(subject=None, body="```\n```"),
                    "The response body is empty after the surrounding "
                    "markup is removed.")

    def test_refuses_an_object_buried_in_prose(self):
        """
        Refuse an object with prose around it, rather than cut it out.

        Cutting an object out of surrounding prose is the heuristic
        that lets a remark by the model become part of a reply. An
        endpoint that explains itself first is misconfigured, and
        reading past the explanation would hide that.
        """
        self.refuse("Here is the reply:\n{0}\nHope it helps.".format(
            self.answer(body=REPLY)),
            "The response could not be parsed as JSON.")

    def test_refuses_a_fenced_object_under_json_object_mode(self):
        """
        Keep the configured mode, and do not try the other one.

        json-object asks the API itself for an object. An answer that
        arrives fenced under that mode means the mode is not working,
        and unwrapping it here would hide a misconfiguration that only
        the operator can fix.
        """
        fenced = "```json\n{0}\n```".format(self.answer(body=REPLY))
        self.refuse(fenced, "The response could not be parsed as JSON.",
                    generation_response_mode="json-object")

    def test_an_upstream_failure_passes_through(self):
        """ Let a provider failure travel to the caller unchanged. """
        class FailingProvider:
            def complete(self, messages, config, request_id=""):
                raise UpstreamTimeoutError()

        with self.assertRaises(UpstreamTimeoutError):
            self.generate(provider=FailingProvider())


class LayerSeparationTest(unittest.TestCase):
    """
    Guard the separation of the web layer from the generation core.

    The core is what the command line and the web application share.
    The moment it reaches for a request object or builds a page, the
    two stop being the same generation, and a fault found in one can no
    longer be reproduced in the other.
    """

    def test_the_core_imports_without_a_web_framework(self):
        """ Import the whole core with Flask and werkzeug blocked. """
        modules = ("reply_writer.generator", "reply_writer.prompts",
                   "reply_writer.formatter", "reply_writer.providers",
                   "reply_writer.errors", "config")
        source = (
            "import sys\n"
            "class Blocker:\n"
            "    def find_module(self, name, path=None):\n"
            "        if name.split('.')[0] in ('flask', 'werkzeug'):\n"
            "            return self\n"
            "    def load_module(self, name):\n"
            "        raise ImportError(name)\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "import " + ", ".join(modules) + "\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", source],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)


class LogPrivacyTest(GeneratorTestCase):
    """
    Guard the invariant that no text of a person's reaches the log.

    This case exists to protect the invariant rather than a feature. A
    log that carried the message, the direction or the reply would keep
    private correspondence on the server after the request that carried
    it had ended, which is exactly what the requirements forbid. It is
    not deleted to make a refactor pass.
    """

    def assert_nothing_entered_was_logged(self, records):
        """ Assert that no recorded line carries any of the text. """
        written = "\n".join(records)
        for text in (MESSAGE, DIRECTION, REPLY, SUBJECT):
            self.assertNotIn(text, written)

    def test_a_successful_generation_writes_no_text(self):
        """ Write no message, direction or reply on the ordinary path. """
        with self.assertLogs(logging.getLogger(), "DEBUG") as recorded:
            # One line of its own, so that assertLogs has something to
            # find even when the generation itself logs nothing.
            logging.getLogger("tests").info("generating")
            draft = self.generate(self.answer(subject=SUBJECT, body=REPLY),
                                  direction=DIRECTION)
        self.assertEqual(draft.body, REPLY)
        self.assert_nothing_entered_was_logged(recorded.output)

    def test_a_refused_answer_writes_no_text(self):
        """ Write none of it when the answer has to be refused either. """
        with self.assertLogs(logging.getLogger(), "DEBUG") as recorded:
            # One line of its own, so that assertLogs has something to
            # find: the generator itself no longer logs a refused
            # answer, since it raises a sanitized diagnostic instead
            # and leaves the log to the entry point that owns it.
            logging.getLogger("tests").info("generating")
            with self.assertRaises(InvalidResponseError):
                self.generate("ご連絡ありがとうございます。" + REPLY,
                              direction=DIRECTION)
        self.assert_nothing_entered_was_logged(recorded.output)

    def test_a_refused_input_writes_no_text(self):
        """ Write none of it when the input itself is refused. """
        with self.assertLogs(logging.getLogger(), "DEBUG") as recorded:
            logging.getLogger("tests").info("generating")
            with self.assertRaises(InputTooLongError):
                self.generate(direction=DIRECTION, max_input_chars=5)
        self.assert_nothing_entered_was_logged(recorded.output)


if __name__ == "__main__":
    unittest.main()
