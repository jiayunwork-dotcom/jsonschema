from collections.abc import Mapping, MutableMapping, Sequence
from urllib.parse import urlsplit
import itertools
import re


class URIDict(MutableMapping):
    """
    Dictionary which uses normalized URIs as keys.
    """

    def normalize(self, uri):
        return urlsplit(uri).geturl()

    def __init__(self, *args, **kwargs):
        self.store = dict()
        self.store.update(*args, **kwargs)

    def __getitem__(self, uri):
        return self.store[self.normalize(uri)]

    def __setitem__(self, uri, value):
        self.store[self.normalize(uri)] = value

    def __delitem__(self, uri):
        del self.store[self.normalize(uri)]

    def __iter__(self):
        return iter(self.store)

    def __len__(self):  # pragma: no cover -- untested, but to be removed
        return len(self.store)

    def __repr__(self):  # pragma: no cover -- untested, but to be removed
        return repr(self.store)


class Unset:
    """
    An as-of-yet unset attribute or unprovided default parameter.
    """

    def __repr__(self):  # pragma: no cover
        return "<unset>"


def format_as_index(container, indices):
    """
    Construct a single string containing indexing operations for the indices.

    For example for a container ``bar``, [1, 2, "foo"] -> bar[1][2]["foo"]

    Arguments:

        container (str):

            A word to use for the thing being indexed

        indices (sequence):

            The indices to format.

    """
    if not indices:
        return container
    return f"{container}[{']['.join(repr(index) for index in indices)}]"


def find_additional_properties(instance, schema):
    """
    Return the set of additional properties for the given ``instance``.

    Weeds out properties that should have been validated by ``properties`` and
    / or ``patternProperties``.

    Assumes ``instance`` is dict-like already.
    """
    properties = schema.get("properties", {})
    patterns = "|".join(schema.get("patternProperties", {}))
    for property in instance:
        if property not in properties:
            if patterns and re.search(patterns, property):
                continue
            yield property


def extras_msg(extras):
    """
    Create an error message for extra items or properties.
    """
    verb = "was" if len(extras) == 1 else "were"
    return ", ".join(repr(extra) for extra in extras), verb


def ensure_list(thing):
    """
    Wrap ``thing`` in a list if it's a single str.

    Otherwise, return it unchanged.
    """
    if isinstance(thing, str):
        return [thing]
    return thing


def _mapping_equal(one, two):
    """
    Check if two mappings are equal using the semantics of `equal`.
    """
    if len(one) != len(two):
        return False
    return all(
        key in two and equal(value, two[key])
        for key, value in one.items()
    )


def _sequence_equal(one, two):
    """
    Check if two sequences are equal using the semantics of `equal`.
    """
    if len(one) != len(two):
        return False
    return all(equal(i, j) for i, j in zip(one, two))


def equal(one, two):
    """
    Check if two things are equal evading some Python type hierarchy semantics.

    Specifically in JSON Schema, evade `bool` inheriting from `int`,
    recursing into sequences to do the same.
    """
    if one is two:
        return True
    if isinstance(one, str) or isinstance(two, str):
        return one == two
    if isinstance(one, Sequence) and isinstance(two, Sequence):
        return _sequence_equal(one, two)
    if isinstance(one, Mapping) and isinstance(two, Mapping):
        return _mapping_equal(one, two)
    return unbool(one) == unbool(two)


def unbool(element, true=object(), false=object()):
    """
    A hack to make True and 1 and False and 0 unique for ``uniq``.
    """
    if element is True:
        return true
    elif element is False:
        return false
    return element


def uniq(container):
    """
    Check if all of a container's elements are unique.

    Tries to rely on the container being recursively sortable, or otherwise
    falls back on (slow) brute force.
    """
    try:
        sort = sorted(unbool(i) for i in container)
        sliced = itertools.islice(sort, 1, None)

        for i, j in zip(sort, sliced):
            if equal(i, j):
                return False

    except (NotImplementedError, TypeError):
        seen = []
        for e in container:
            e = unbool(e)

            for i in seen:
                if equal(i, e):
                    return False

            seen.append(e)
    return True


def find_evaluated_item_indexes_by_schema(
    validator, instance, schema, schema_path=None,
):
    """
    Get all indexes of items that get evaluated under the current schema.

    Covers all keywords related to unevaluatedItems: items, prefixItems, if,
    then, else, contains, unevaluatedItems, allOf, oneOf, anyOf.

    Conditional keywords (``if`` and ``contains``) are checked through the
    per-validation-run memoization held by the validator, so that the same
    condition at the same instance location is never evaluated twice within
    a single validation run -- the result already produced while validating
    is reused here, and vice versa.
    """
    if validator.is_type(schema, "boolean"):
        return []
    if schema_path is None:
        schema_path = validator._schema_path
    evaluated_indexes = []

    def located(subschema, *location, index=None):
        instance_path = validator._instance_path
        if index is not None:
            instance_path = (*instance_path, index)
        return validator.evolve(
            schema=subschema,
            _schema_path=(*schema_path, *location),
            _instance_path=instance_path,
        )

    if "items" in schema:
        return list(range(len(instance)))

    ref = schema.get("$ref")
    if ref is not None:
        resolved = validator._resolver.lookup(ref)
        ref_path = (*schema_path, "$ref", ref)
        evaluated_indexes.extend(
            find_evaluated_item_indexes_by_schema(
                validator.evolve(
                    schema=resolved.contents,
                    _resolver=resolved.resolver,
                    _schema_path=ref_path,
                ),
                instance,
                resolved.contents,
                schema_path=ref_path,
            ),
        )

    dynamicRef = schema.get("$dynamicRef")
    if dynamicRef is not None:
        resolved = validator._resolver.lookup(dynamicRef)
        ref_path = (*schema_path, "$dynamicRef", dynamicRef)
        evaluated_indexes.extend(
            find_evaluated_item_indexes_by_schema(
                validator.evolve(
                    schema=resolved.contents,
                    _resolver=resolved.resolver,
                    _schema_path=ref_path,
                ),
                instance,
                resolved.contents,
                schema_path=ref_path,
            ),
        )

    if "prefixItems" in schema:
        evaluated_indexes += list(range(len(schema["prefixItems"])))

    if "if" in schema:
        if_path = (*schema_path, "if")
        if validator.evaluate_if(
            schema["if"], instance, schema_path=if_path,
        ):
            evaluated_indexes += find_evaluated_item_indexes_by_schema(
                located(schema["if"], "if"),
                instance,
                schema["if"],
                schema_path=if_path,
            )
            if "then" in schema:
                then_path = (*schema_path, "then")
                evaluated_indexes += find_evaluated_item_indexes_by_schema(
                    located(schema["then"], "then"),
                    instance,
                    schema["then"],
                    schema_path=then_path,
                )
        elif "else" in schema:
            else_path = (*schema_path, "else")
            evaluated_indexes += find_evaluated_item_indexes_by_schema(
                located(schema["else"], "else"),
                instance,
                schema["else"],
                schema_path=else_path,
            )

    if "contains" in schema:
        contains_path = (*schema_path, "contains")
        for k, v in enumerate(instance):
            if validator.evaluate_contains(
                contains_schema=schema["contains"],
                item=v,
                schema_path=contains_path,
                index=k,
            ):
                evaluated_indexes.append(k)

    if "unevaluatedItems" in schema:
        for k, v in enumerate(instance):
            if located(
                schema["unevaluatedItems"],
                "unevaluatedItems",
                index=k,
            ).is_valid(v):
                evaluated_indexes.append(k)

    for keyword in ["allOf", "oneOf", "anyOf"]:
        if keyword in schema:
            for index, subschema in enumerate(schema[keyword]):
                location = (keyword, index)
                errs = next(
                    validator.descend(
                        instance, subschema, _location=location,
                    ),
                    None,
                )
                if errs is None:
                    sub_path = (*schema_path, *location)
                    evaluated_indexes += find_evaluated_item_indexes_by_schema(
                        located(subschema, *location),
                        instance,
                        subschema,
                        schema_path=sub_path,
                    )

    return evaluated_indexes


def find_evaluated_property_keys_by_schema(
    validator, instance, schema, schema_path=None,
):
    """
    Get all keys of items that get evaluated under the current schema.

    Covers all keywords related to unevaluatedProperties: properties,
    additionalProperties, unevaluatedProperties, patternProperties,
    dependentSchemas, allOf, oneOf, anyOf, if, then, else.

    As with `find_evaluated_item_indexes_by_schema`, ``if`` conditions are
    looked up through the validator's per-validation-run memoization rather
    than re-evaluated.
    """
    if validator.is_type(schema, "boolean"):
        return []
    if schema_path is None:
        schema_path = validator._schema_path
    evaluated_keys = []

    def located(subschema, *location, key=None):
        instance_path = validator._instance_path
        if key is not None:
            instance_path = (*instance_path, key)
        return validator.evolve(
            schema=subschema,
            _schema_path=(*schema_path, *location),
            _instance_path=instance_path,
        )

    ref = schema.get("$ref")
    if ref is not None:
        resolved = validator._resolver.lookup(ref)
        ref_path = (*schema_path, "$ref", ref)
        evaluated_keys.extend(
            find_evaluated_property_keys_by_schema(
                validator.evolve(
                    schema=resolved.contents,
                    _resolver=resolved.resolver,
                    _schema_path=ref_path,
                ),
                instance,
                resolved.contents,
                schema_path=ref_path,
            ),
        )

    dynamicRef = schema.get("$dynamicRef")
    if dynamicRef is not None:
        resolved = validator._resolver.lookup(dynamicRef)
        ref_path = (*schema_path, "$dynamicRef", dynamicRef)
        evaluated_keys.extend(
            find_evaluated_property_keys_by_schema(
                validator.evolve(
                    schema=resolved.contents,
                    _resolver=resolved.resolver,
                    _schema_path=ref_path,
                ),
                instance,
                resolved.contents,
                schema_path=ref_path,
            ),
        )

    properties = schema.get("properties")
    if validator.is_type(properties, "object"):
        evaluated_keys += properties.keys() & instance.keys()

    for keyword in ["additionalProperties", "unevaluatedProperties"]:
        if (subschema := schema.get(keyword)) is None:
            continue
        for key, value in instance.items():
            if is_valid(
                validator.descend(
                    value,
                    subschema,
                    path=key,
                    _location=(keyword,),
                ),
            ):
                evaluated_keys.append(key)

    if "patternProperties" in schema:
        for property in instance:
            for pattern in schema["patternProperties"]:
                if re.search(pattern, property):
                    evaluated_keys.append(property)

    if "dependentSchemas" in schema:
        for property, subschema in schema["dependentSchemas"].items():
            if property not in instance:
                continue
            sub_path = (*schema_path, "dependentSchemas", property)
            evaluated_keys += find_evaluated_property_keys_by_schema(
                located(subschema, "dependentSchemas", property),
                instance,
                subschema,
                schema_path=sub_path,
            )

    for keyword in ["allOf", "oneOf", "anyOf"]:
        for index, subschema in enumerate(schema.get(keyword, [])):
            location = (keyword, index)
            if not is_valid(
                validator.descend(
                    instance, subschema, _location=location,
                ),
            ):
                continue
            sub_path = (*schema_path, *location)
            evaluated_keys += find_evaluated_property_keys_by_schema(
                located(subschema, *location),
                instance,
                subschema,
                schema_path=sub_path,
            )

    if "if" in schema:
        if_path = (*schema_path, "if")
        if validator.evaluate_if(
            schema["if"], instance, schema_path=if_path,
        ):
            evaluated_keys += find_evaluated_property_keys_by_schema(
                located(schema["if"], "if"),
                instance,
                schema["if"],
                schema_path=if_path,
            )
            if "then" in schema:
                then_path = (*schema_path, "then")
                evaluated_keys += find_evaluated_property_keys_by_schema(
                    located(schema["then"], "then"),
                    instance,
                    schema["then"],
                    schema_path=then_path,
                )
        elif "else" in schema:
            else_path = (*schema_path, "else")
            evaluated_keys += find_evaluated_property_keys_by_schema(
                located(schema["else"], "else"),
                instance,
                schema["else"],
                schema_path=else_path,
            )

    return evaluated_keys


def is_valid(errs_it):
    """Whether there are no errors in the given iterator."""
    return next(errs_it, None) is None
