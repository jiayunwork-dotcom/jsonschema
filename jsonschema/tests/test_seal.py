"""
Tests for `jsonschema.protocols.Validator.seal_formats`.
"""

from unittest import TestCase

from referencing import Registry
from referencing.exceptions import NoSuchResource
import referencing.jsonschema

from jsonschema import Draft7Validator, Draft202012Validator, FormatChecker
from jsonschema.exceptions import FormatSealError, ValidationError

DRAFT = "https://json-schema.org/draft/2020-12/schema"


def resource(contents, dialect=DRAFT):
    return referencing.jsonschema.specification_with(
        dialect_id=dialect,
    ).create_resource(contents)


class SealFormatsTest(TestCase):
    def setUp(self):
        self.checker = FormatChecker(formats=["email", "date", "ipv4"])

    def sealed(self, schema, **kwargs):
        kwargs.setdefault("format_checker", self.checker)
        return Draft202012Validator(schema, **kwargs).seal_formats()

    def test_it_returns_a_validator_of_the_same_class(self):
        validator = self.sealed({"type": "integer"})
        self.assertIsInstance(validator, Draft202012Validator)

    def test_it_validates_formats(self):
        validator = self.sealed({"format": "email"})
        self.assertTrue(validator.is_valid("someone@example.com"))
        self.assertFalse(validator.is_valid("not-an-email"))

    def test_errors_are_reported_as_usual(self):
        validator = self.sealed({"format": "email"})
        with self.assertRaises(ValidationError) as cm:
            validator.validate("nope")
        self.assertEqual(cm.exception.validator, "format")

    def test_public_errors_use_the_sealed_schema(self):
        validator = self.sealed({"format": "email"})
        self.assertEqual(
            validator.public_errors("nope"),
            [{"path": [], "keyword": "format", "context": []}],
        )

    def test_it_seals_formats_in_unselected_branches(self):
        validator = self.sealed(
            {
                "if": {"properties": {"k": {"const": 1}}},
                "then": {"properties": {"t": {"format": "date"}}},
                "else": {"properties": {"e": {"format": "ipv4"}}},
                "anyOf": [
                    {"properties": {"a": {"format": "email"}}},
                    {"properties": {"b": {"format": "ipv4"}}},
                ],
            },
        )
        self.assertIn("ipv4", validator.format_checker.checkers)

    def test_it_seals_formats_in_every_object_keyword(self):
        validator = self.sealed(
            {
                "dependentSchemas": {"a": {"format": "email"}},
                "properties": {"b": {"format": "email"}},
                "patternProperties": {"c": {"format": "email"}},
                "additionalProperties": {"format": "email"},
                "unevaluatedProperties": {"format": "email"},
                "propertyNames": {"format": "email"},
            },
        )
        self.assertTrue(validator.format_checker.checkers)

    def test_it_seals_formats_in_every_array_keyword(self):
        self.sealed(
            {
                "prefixItems": [{"format": "email"}],
                "allOf": [{"format": "email"}],
                "anyOf": [{"format": "email"}],
                "oneOf": [{"format": "email"}],
                "items": {"format": "email"},
                "unevaluatedItems": {"format": "email"},
                "contains": {"format": "email"},
            },
        )

    def test_it_seals_formats_under_a_sibling_not(self):
        self.sealed({"not": {"format": "email"}})

    def test_it_follows_references(self):
        validator = self.sealed(
            {"$ref": "#/$defs/a", "$defs": {"a": {"format": "email"}}},
        )
        self.assertFalse(validator.is_valid("nope"))

    def test_it_does_not_check_unreferenced_definitions(self):
        self.sealed({"$defs": {"unused": {"format": "not-a-format"}}})

    def test_it_checks_referenced_definitions(self):
        with self.assertRaises(FormatSealError):
            self.sealed(
                {
                    "$ref": "#/$defs/used",
                    "$defs": {"used": {"format": "nope"}},
                },
            )

    def test_it_reaches_external_resources(self):
        registry = Registry().with_resource(
            "https://example.com/ext",
            resource({"format": "email"}),
        )
        validator = self.sealed(
            {"$ref": "https://example.com/ext"},
            registry=registry,
        )
        self.assertFalse(validator.is_valid("nope"))

    def test_it_does_not_run_format_checker_functions(self):
        checker = FormatChecker(formats=[])
        called = []

        @checker.checks("boom", raises=ValueError)
        def boom(instance):
            called.append(instance)
            return False

        validator = Draft202012Validator(
            {"format": "boom"},
            format_checker=checker,
        ).seal_formats()

        self.assertEqual(called, [])
        self.assertFalse(validator.is_valid("anything"))

    def test_it_fixes_the_exception_types_of_a_format(self):
        checker = FormatChecker(formats=[])

        @checker.checks("boom", raises=ZeroDivisionError)
        def boom(instance):
            raise ZeroDivisionError("bang")

        validator = Draft202012Validator(
            {"format": "boom"},
            format_checker=checker,
        ).seal_formats()

        self.assertEqual(
            validator.format_checker.checkers["boom"][1],
            ZeroDivisionError,
        )

    def test_it_raises_for_an_unregistered_format(self):
        with self.assertRaises(FormatSealError) as cm:
            self.sealed({"format": "nope"})
        self.assertIn("nope", str(cm.exception))

    def test_it_raises_without_a_format_checker(self):
        with self.assertRaises(FormatSealError):
            Draft202012Validator({"format": "email"}).seal_formats()

    def test_it_raises_for_an_unselected_unregistered_format(self):
        with self.assertRaises(FormatSealError):
            self.sealed(
                {"anyOf": [{"format": "email"}, {"format": "nope"}]},
            )

    def test_it_validates_the_structure_before_formats(self):
        with self.assertRaises(FormatSealError) as cm:
            self.sealed({"type": 12, "format": "nope"})
        self.assertIn("invalid", str(cm.exception))

    def test_it_raises_for_a_non_draft202012_root(self):
        with self.assertRaises(FormatSealError):
            Draft202012Validator(
                {"$schema": "http://json-schema.org/draft-07/schema#"},
                format_checker=self.checker,
            ).seal_formats()

    def test_it_raises_for_a_non_draft202012_reference(self):
        registry = Registry().with_resource(
            "https://example.com/ext",
            resource(
                {"$schema": "http://json-schema.org/draft-07/schema#"},
                dialect="http://json-schema.org/draft-07/schema",
            ),
        )
        with self.assertRaises(FormatSealError):
            self.sealed(
                {"$ref": "https://example.com/ext"},
                registry=registry,
            )

    def test_it_raises_for_a_non_draft202012_validator(self):
        with self.assertRaises(FormatSealError):
            Draft7Validator({}, format_checker=self.checker).seal_formats()

    def test_it_raises_for_dynamic_ref(self):
        with self.assertRaises(FormatSealError):
            self.sealed(
                {
                    "$dynamicRef": "#a",
                    "$defs": {"a": {"$dynamicAnchor": "a"}},
                },
            )

    def test_it_raises_for_an_unresolvable_reference(self):
        with self.assertRaises(FormatSealError):
            self.sealed({"$ref": "https://example.com/nowhere"})

    def test_it_raises_for_a_boolean_false_schema_is_allowed(self):
        self.sealed(False)
        self.sealed(True)

    def test_it_ends_on_reference_cycles(self):
        registry = Registry().with_resource(
            "https://example.com/ext",
            resource(
                {
                    "$id": "https://example.com/ext",
                    "properties": {"a": {"$ref": "#"}},
                    "format": "email",
                },
            ),
        )
        validator = self.sealed(
            {"$ref": "https://example.com/ext"},
            registry=registry,
        )
        self.assertFalse(validator.is_valid("nope"))

    def test_it_retrieves_each_resource_uri_at_most_once(self):
        retrieved = []

        def retrieve(uri):
            retrieved.append(uri)
            return resource(
                {
                    "$id": uri,
                    "properties": {"a": {"$ref": uri}},
                    "format": "email",
                },
            )

        registry = Registry(retrieve=retrieve)
        self.sealed(
            {
                "properties": {
                    "a": {"$ref": "https://example.com/x"},
                    "b": {"$ref": "https://example.com/x"},
                },
            },
            registry=registry,
        )
        self.assertEqual(retrieved, ["https://example.com/x"])

    def test_it_retrieves_each_resource_uri_at_most_once_when_failing(self):
        retrieved = []

        def retrieve(uri):
            retrieved.append(uri)
            raise NoSuchResource(ref=uri)

        registry = Registry(retrieve=retrieve)
        with self.assertRaises(FormatSealError):
            self.sealed({"$ref": "https://example.com/x"}, registry=registry)
        self.assertEqual(retrieved, ["https://example.com/x"])

    def test_the_sealed_validator_does_not_use_the_original_registry(self):
        retrieved = []

        def retrieve(uri):
            retrieved.append(uri)
            raise AssertionError("the sealed validator retrieved a resource")

        registry = Registry(retrieve=retrieve).with_resource(
            "https://example.com/ext",
            resource({"format": "email"}),
        )
        validator = self.sealed(
            {"$ref": "https://example.com/ext"},
            registry=registry,
        )
        self.assertFalse(validator.is_valid("nope"))
        self.assertEqual(retrieved, [])

    def test_later_changes_to_the_schema_do_not_affect_the_seal(self):
        schema = {"format": "email"}
        validator = self.sealed(schema)
        schema["format"] = "date"
        self.assertFalse(validator.is_valid("nope"))

    def test_later_changes_to_the_format_checker_do_not_affect_the_seal(self):
        validator = self.sealed({"format": "email"})
        self.checker.checkers.pop("email")
        self.assertFalse(validator.is_valid("nope"))

    def test_later_changes_to_a_resource_do_not_affect_the_seal(self):
        contents = {"format": "email"}
        registry = Registry().with_resource(
            "https://example.com/ext",
            resource(contents),
        )
        validator = self.sealed(
            {"$ref": "https://example.com/ext"},
            registry=registry,
        )
        contents["format"] = "date"
        self.assertFalse(validator.is_valid("nope"))

    def test_a_later_seal_sees_the_changes(self):
        validator = Draft202012Validator(
            {"format": "email"},
            format_checker=self.checker,
        )
        first = validator.seal_formats()
        self.checker.checkers["email"] = (
            lambda instance: instance == "only",
            (),
        )
        second = self.sealed({"format": "email"})
        self.assertFalse(first.is_valid("only"))
        self.assertTrue(second.is_valid("only"))
        self.assertFalse(second.is_valid("nope"))

    def test_an_unsealed_validator_still_ignores_unknown_formats(self):
        validator = Draft202012Validator(
            {"format": "nope"},
            format_checker=self.checker,
        )
        self.assertTrue(validator.is_valid("anything"))

    def test_sealing_an_already_sealed_validator_is_idempotent(self):
        validator = self.sealed({"format": "email"}).seal_formats()
        self.assertFalse(validator.is_valid("nope"))

    def test_unevaluated_properties_use_sealed_formats(self):
        validator = self.sealed(
            {
                "allOf": [{"properties": {"a": {"format": "date"}}}],
                "unevaluatedProperties": {"format": "email"},
            },
        )
        self.assertTrue(
            validator.is_valid({"a": "2020-01-01", "b": "x@y.com"}),
        )
        self.assertFalse(
            validator.is_valid({"a": "2020-01-01", "b": "nope"}),
        )

    def test_unevaluated_items_use_sealed_formats(self):
        validator = self.sealed(
            {
                "contains": {"format": "date"},
                "unevaluatedItems": {"format": "email"},
            },
        )
        self.assertTrue(validator.is_valid(["2020-01-01", "x@y.com"]))
        self.assertFalse(validator.is_valid(["2020-01-01", "nope"]))

    def test_combinators_use_sealed_formats(self):
        validator = self.sealed(
            {
                "anyOf": [
                    {"format": "email"},
                    {"format": "date"},
                ],
            },
        )
        self.assertTrue(validator.is_valid("x@y.com"))
        self.assertFalse(validator.is_valid("nope"))

    def test_conditional_branches_use_sealed_formats(self):
        validator = self.sealed(
            {
                "if": {"type": "string"},
                "then": {"format": "email"},
                "else": {"format": "date"},
            },
        )
        self.assertTrue(validator.is_valid("x@y.com"))
        self.assertFalse(validator.is_valid("nope"))

    def test_it_raises_for_a_validator_using_a_ref_resolver(self):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            from jsonschema import RefResolver

            validator = Draft202012Validator(
                {"format": "email"},
                format_checker=self.checker,
                resolver=RefResolver("", {}),
            )
        with self.assertRaises(FormatSealError):
            validator.seal_formats()

