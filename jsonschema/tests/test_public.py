from unittest import TestCase

from referencing import Registry
import referencing.jsonschema

from jsonschema import Draft202012Validator, exceptions


class PublicErrorsTest(TestCase):
    Validator = Draft202012Validator

    def public(self, schema, instance, **kwargs):
        return self.Validator(schema, **kwargs).public_errors(instance)

    def test_a_valid_instance_has_no_errors(self):
        self.assertEqual(self.public({"type": "integer"}, 12), [])

    def test_errors_carry_only_path_keyword_and_context(self):
        schema = {"properties": {"a": {"type": "integer"}}}
        self.assertEqual(
            self.public(schema, {"a": "x"}),
            [{"path": ["a"], "keyword": "type", "context": []}],
        )

    def test_a_root_error_has_an_empty_path(self):
        self.assertEqual(
            self.public({"type": "integer"}, "x"),
            [{"path": [], "keyword": "type", "context": []}],
        )

    def test_array_indices_are_integers(self):
        self.assertEqual(
            self.public(
                {"prefixItems": [{"type": "integer"}]},
                ["x"],
            ),
            [{"path": [0], "keyword": "type", "context": []}],
        )

    def test_multiple_errors_are_in_validation_order(self):
        schema = {
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["c"],
        }
        self.assertEqual(
            self.public(schema, {"a": "x", "b": "y"}),
            [
                {"path": ["a"], "keyword": "type", "context": []},
                {"path": ["b"], "keyword": "type", "context": []},
                {"path": [], "keyword": "required", "context": []},
            ],
        )

    def test_context_is_nested(self):
        schema = {
            "properties": {
                "a": {"anyOf": [{"type": "string"}, {"type": "number"}]},
            },
        }
        self.assertEqual(
            self.public(schema, {"a": []}),
            [
                {
                    "path": ["a"],
                    "keyword": "anyOf",
                    "context": [
                        {"path": ["a"], "keyword": "type", "context": []},
                        {"path": ["a"], "keyword": "type", "context": []},
                    ],
                },
            ],
        )

    def test_a_boolean_false_schema_has_no_keyword(self):
        self.assertEqual(
            self.public(False, 12),
            [{"path": [], "keyword": None, "context": []}],
        )

    def test_no_messages_instances_or_schemas_leak(self):
        report = self.public(
            {"properties": {"a": {"type": "integer"}}},
            {"a": "a secret value"},
        )
        self.assertEqual(
            report,
            [{"path": ["a"], "keyword": "type", "context": []}],
        )
        serialized = repr(report)
        self.assertNotIn("secret", serialized)
        self.assertNotIn("message", serialized)


class PrivateTest(TestCase):
    Validator = Draft202012Validator

    def public(self, schema, instance):
        return self.Validator(schema).public_errors(instance)

    def test_a_private_location_is_redacted(self):
        schema = {
            "properties": {
                "secret": {"x-private": True, "type": "integer"},
            },
        }
        self.assertEqual(
            self.public(schema, {"secret": "x"}),
            [{"path": ["secret"], "keyword": None, "context": []}],
        )

    def test_descendants_of_a_private_location_are_redacted(self):
        schema = {
            "properties": {
                "secret": {
                    "x-private": True,
                    "properties": {"deep": {"type": "integer"}},
                },
            },
        }
        self.assertEqual(
            self.public(schema, {"secret": {"deep": "x"}}),
            [{"path": ["secret"], "keyword": None, "context": []}],
        )

    def test_descendants_of_a_private_root_append_the_root(self):
        schema = {
            "properties": {
                "public": {"type": "integer"},
                "secret": {
                    "x-private": True,
                    "properties": {"deep": {"type": "integer"}},
                },
            },
        }
        self.assertEqual(
            self.public(schema, {"public": "x", "secret": {"deep": "x"}}),
            [
                {"path": ["public"], "keyword": "type", "context": []},
                {"path": ["secret"], "keyword": None, "context": []},
            ],
        )

    def test_the_outermost_private_root_wins(self):
        schema = {
            "properties": {
                "secret": {
                    "x-private": True,
                    "properties": {
                        "deep": {
                            "x-private": True,
                            "properties": {"deepest": {"type": "integer"}},
                        },
                    },
                },
            },
        }
        self.assertEqual(
            self.public(
                schema,
                {"secret": {"deep": {"deepest": "x"}}},
            ),
            [{"path": ["secret"], "keyword": None, "context": []}],
        )

    def test_a_private_root_redacts_the_root_error(self):
        self.assertEqual(
            self.public({"x-private": True, "type": "integer"}, "x"),
            [{"path": [], "keyword": None, "context": []}],
        )

    def test_private_context_entries_are_redacted(self):
        schema = {
            "anyOf": [
                {"properties": {"a": {"x-private": True, "type": "integer"}}},
                {"properties": {"a": {"type": "string"}}},
            ],
        }
        self.assertEqual(
            self.public(schema, {"a": []}),
            [
                {
                    "path": [],
                    "keyword": "anyOf",
                    "context": [
                        {"path": ["a"], "keyword": None, "context": []},
                        {"path": ["a"], "keyword": None, "context": []},
                    ],
                },
            ],
        )

    def test_a_private_marker_in_an_unvisited_branch_still_counts(self):
        schema = {
            "anyOf": [
                {"required": ["a"]},
                {
                    "properties": {
                        "a": {"x-private": True, "type": "integer"},
                    },
                },
            ],
            "properties": {"a": {"type": "string"}},
        }
        # The anyOf is satisfied by its first branch, so the marked second
        # branch is never validated against the instance.
        self.assertEqual(
            self.public(schema, {"a": 1}),
            [{"path": ["a"], "keyword": None, "context": []}],
        )

    def test_private_applies_along_pattern_properties(self):
        schema = {
            "patternProperties": {
                "^secret": {"x-private": True, "type": "integer"},
            },
        }
        self.assertEqual(
            self.public(schema, {"secret1": "x"}),
            [{"path": ["secret1"], "keyword": None, "context": []}],
        )

    def test_private_applies_along_prefix_items(self):
        schema = {"prefixItems": [{"x-private": True, "type": "integer"}]}
        self.assertEqual(
            self.public(schema, ["x"]),
            [{"path": [0], "keyword": None, "context": []}],
        )

    def test_private_applies_along_items_after_prefix_items(self):
        schema = {
            "prefixItems": [{"type": "integer"}],
            "items": {"x-private": True, "type": "integer"},
        }
        self.assertEqual(
            self.public(schema, ["x", "y"]),
            [
                {"path": [0], "keyword": "type", "context": []},
                {"path": [1], "keyword": None, "context": []},
            ],
        )

    def test_private_applies_along_all_of(self):
        schema = {"allOf": [{"properties": {"a": {"x-private": True}}}]}
        self.assertEqual(
            self.public(schema, {"a": 1}),
            [],
        )
        schema["allOf"][0]["properties"]["a"]["type"] = "string"
        self.assertEqual(
            self.public(schema, {"a": 1}),
            [{"path": ["a"], "keyword": None, "context": []}],
        )

    def test_a_private_marker_is_only_true(self):
        schema = {"properties": {"a": {"x-private": "yes", "type": "integer"}}}
        self.assertEqual(
            self.public(schema, {"a": "x"}),
            [{"path": ["a"], "keyword": "type", "context": []}],
        )


class ReferencesTest(TestCase):
    Validator = Draft202012Validator

    def test_a_ref_is_followed_to_find_markers(self):
        schema = {
            "$id": "https://example.com/root",
            "$defs": {
                "secret": {"x-private": True, "type": "integer"},
            },
            "properties": {"a": {"$ref": "#/$defs/secret"}},
        }
        self.assertEqual(
            self.Validator(schema).public_errors({"a": "x"}),
            [{"path": ["a"], "keyword": None, "context": []}],
        )

    def test_external_refs_use_the_registry(self):
        registry = Registry().with_contents(
            [("https://example.com/remote", {"x-private": True})],
            default_specification=referencing.jsonschema.DRAFT202012,
        )
        schema = {"$ref": "https://example.com/remote"}
        # The external schema does not constrain 12, so there is no error to
        # redact, but the marked root is still discovered via the registry.
        self.assertEqual(
            self.Validator(schema, registry=registry).public_errors(12),
            [],
        )

        registry = Registry().with_contents(
            [
                (
                    "https://example.com/remote",
                    {
                        "x-private": True,
                        "type": "integer",
                    },
                ),
            ],
            default_specification=referencing.jsonschema.DRAFT202012,
        )
        self.assertEqual(
            self.Validator(schema, registry=registry).public_errors("x"),
            [{"path": [], "keyword": None, "context": []}],
        )

    def test_a_reference_cycle_terminates(self):
        schema = {
            "$id": "https://example.com/root",
            "type": "object",
            "properties": {
                "child": {"$ref": "#"},
                "secret": {"x-private": True, "type": "integer"},
            },
        }
        self.assertEqual(
            self.Validator(schema).public_errors(
                {"child": {"child": {"secret": "x"}}},
            ),
            [
                {
                    "path": ["child", "child", "secret"],
                    "keyword": None,
                    "context": [],
                },
            ],
        )

    def test_a_cycle_at_the_same_location_terminates(self):
        # Validation short-circuits at the first anyOf branch, but marker
        # discovery walks the second, where the reference cycles back to the
        # same schema at the same instance location.
        schema = {
            "$id": "https://example.com/root",
            "anyOf": [
                {"type": "integer"},
                {"allOf": [{"$ref": "#/$defs/loop"}]},
            ],
            "$defs": {
                "loop": {
                    "anyOf": [
                        {"type": "string"},
                        {"allOf": [{"$ref": "#/$defs/loop"}]},
                    ],
                },
            },
        }
        self.assertEqual(self.Validator(schema).public_errors(12), [])

    def test_unresolvable_references_raise(self):
        with self.assertRaises(exceptions.PublicErrorsError) as e:
            self.Validator(
                {"$ref": "https://nowhere.invalid/x"},
            ).public_errors(
                12,
            )
        self.assertEqual(str(e.exception), "public diagnostics unavailable")

    def test_unresolvable_references_in_markers_also_raise(self):
        schema = {
            "anyOf": [
                {"properties": {"a": {"$ref": "https://nowhere.invalid/x"}}},
                {"type": "integer"},
            ],
        }
        with self.assertRaises(exceptions.PublicErrorsError):
            self.Validator(schema).public_errors({"a": 1})


class FormatTest(TestCase):
    def test_marker_discovery_does_not_run_format_checkers(self):
        class Exploding:
            def check(self, instance, format):
                raise AssertionError("format checkers must not be run")

        # The marked branch is never validated (the first branch succeeds),
        # so only marker discovery would visit it -- and it must not run the
        # format checker while doing so.
        schema = {
            "anyOf": [
                {"type": "integer"},
                {"x-private": True, "format": "email", "type": "integer"},
            ],
        }
        validator = Draft202012Validator(schema, format_checker=Exploding())
        self.assertEqual(validator.public_errors(12), [])

    def test_an_unmarked_format_error_is_reported(self):
        validator = Draft202012Validator(
            {"format": "email"},
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        )
        self.assertEqual(
            validator.public_errors("not an email"),
            [{"path": [], "keyword": "format", "context": []}],
        )


class LegacyTest(TestCase):
    def test_legacy_ref_resolver_is_used(self):
        from jsonschema.validators import _RefResolver

        schema = {
            "properties": {
                "secret": {"$ref": "#/definitions/secret"},
            },
            "definitions": {
                "secret": {"x-private": True, "type": "integer"},
            },
        }
        resolver = _RefResolver.from_schema(schema)
        validator = Draft202012Validator(schema, resolver=resolver)
        self.assertEqual(
            validator.public_errors({"secret": "x"}),
            [{"path": ["secret"], "keyword": None, "context": []}],
        )


class PerCallTest(TestCase):
    def test_registries_are_used_per_call(self):
        schema = {"$ref": "https://example.com/remote"}
        empty = Draft202012Validator(schema, registry=Registry())
        with self.assertRaises(exceptions.PublicErrorsError):
            empty.public_errors(12)

        registry = Registry().with_contents(
            [("https://example.com/remote", {"type": "integer"})],
            default_specification=referencing.jsonschema.DRAFT202012,
        )
        validator = Draft202012Validator(schema, registry=registry)
        self.assertEqual(
            validator.public_errors("x"),
            [
                {"path": [], "keyword": "type", "context": []},
            ],
        )

    def test_repeated_calls_do_not_share_state(self):
        registry = Registry().with_contents(
            [("https://example.com/remote", {"type": "integer"})],
            default_specification=referencing.jsonschema.DRAFT202012,
        )
        validator = Draft202012Validator(
            {"$ref": "https://example.com/remote"},
            registry=registry,
        )
        self.assertEqual(len(validator.public_errors("x")), 1)
        self.assertEqual(validator.public_errors(12), [])

    def test_a_retrieval_function_is_called_once_per_call(self):
        calls = []

        def retrieve(uri):
            calls.append(uri)
            return referencing.jsonschema.DRAFT202012.create_resource(
                {"type": "integer"},
            )

        registry = Registry(retrieve=retrieve)
        validator = Draft202012Validator(
            {
                "properties": {
                    "a": {"$ref": "https://example.com/a"},
                    "b": {"$ref": "https://example.com/a"},
                },
            },
            registry=registry,
        )
        self.assertEqual(
            validator.public_errors({"a": "x", "b": "y"}),
            [
                {"path": ["a"], "keyword": "type", "context": []},
                {"path": ["b"], "keyword": "type", "context": []},
            ],
        )
        self.assertEqual(calls, ["https://example.com/a"])
