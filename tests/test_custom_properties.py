"""Custom property entries are validated against the k-type's form."""

import pytest
import responses

from dsms.knowledge.kitem import KItem
from dsms.knowledge.ktype import KType
from dsms.knowledge.webform import Entry

# A form as the backend stores it in `KType.custom_properties` (camelCase).
FORM = {
    "sections": [
        {
            "id": "section-1",
            "name": "Material",
            "inputs": [
                {
                    "id": "color",
                    "label": "Color",
                    "widget": "Select",
                    "selectOptions": [{"key": "red", "label": "red"}],
                },
                {
                    "id": "size",
                    "label": "Size",
                    "widget": "Number",
                    "value": 3,
                },
                {"id": "homepage", "label": "Homepage", "widget": "URL"},
                {"id": "rating", "label": "Rating", "widget": "Star rating"},
                {"id": "formula", "label": "Formula", "widget": "LaTeX"},
                {"id": "term", "label": "Term", "widget": "Vocabulary select"},
                {"id": "pairs", "label": "Pairs", "widget": "Key-value pairs"},
                {"id": "rows", "label": "Rows", "widget": "Array group"},
            ],
        }
    ]
}
KTYPE = KType(id="material", name="Material", custom_properties=FORM)


@pytest.fixture
def dsms(custom_address):
    from dsms.core.dsms import DSMS

    with pytest.warns(UserWarning, match="No authentication details"):
        return DSMS(
            host_url=custom_address, ping=False, auto_fetch_ktypes=False
        )


def validate(entry_id, value):
    entry = Entry(id=entry_id, label=entry_id, value=value)
    return KItem.validate_custom_property_entry(entry, KTYPE)


@responses.activate
def test_select_values_are_checked_against_the_spec_options(dsms):
    assert validate("color", "red").value.label == "red"
    with pytest.raises(ValueError, match="not a valid select option"):
        validate("color", "blue")


@responses.activate
def test_the_default_value_comes_from_the_spec(dsms):
    assert validate("size", None).value == 3


@responses.activate
@pytest.mark.parametrize(
    "entry_id, value",
    [
        ("homepage", "https://example.org"),
        ("rating", 4),
        ("formula", "E = mc^2"),
        ("term", {"key": "https://w3id.org/x", "label": "X"}),
        ("term", "https://w3id.org/x"),
        ("pairs", [{"key": "a", "value": "1"}]),
        ("rows", [{"col": 1}, {"col": 2}]),
    ],
)
def test_the_newer_widgets_are_accepted(dsms, entry_id, value):
    assert validate(entry_id, value).value == value


@responses.activate
def test_a_wrong_type_for_a_newer_widget_is_rejected(dsms):
    with pytest.raises(ValueError, match="invalid"):
        validate("homepage", 42)


def test_a_flat_dict_takes_the_unit_from_the_spec():
    from dsms.knowledge.utils import _transform_custom_properties_schema

    form = {
        "sections": [
            {
                "id": "s",
                "name": "Geometry",
                "inputs": [
                    {
                        "id": "length",
                        "label": "Length",
                        "widget": "Number",
                        "measurementUnit": {
                            "label": "Millimetre",
                            "symbol": "mm",
                        },
                    }
                ],
            }
        ]
    }

    result = _transform_custom_properties_schema({"Length": 3}, form)

    entry = result["sections"][0]["entries"][0]
    assert entry["value"] == 3
    assert entry["measurement_unit"]["symbol"] == "mm"


def stored_kitem(kitem_id, color):
    """A KItem as DSMS returns it, with a value for the `color` select."""
    return {
        "id": kitem_id,
        "name": "foo123",
        "ktype_id": "material",
        "custom_properties": {
            "content": {
                "sections": [
                    {
                        "id": "section-1",
                        "name": "Material",
                        "entries": [
                            {"id": "color", "label": "Color", "value": color}
                        ],
                    }
                ]
            }
        },
    }


@responses.activate
def test_a_stored_value_that_no_longer_fits_the_form_still_loads(
    dsms, get_mock_kitem_ids
):
    from dsms.knowledge.utils import _kitem_from_backend

    dsms.session.ktypes["material"] = KTYPE
    payload = stored_kitem(get_mock_kitem_ids[0], "blue")

    with pytest.warns(UserWarning, match="kept as stored in DSMS"):
        kitem = _kitem_from_backend(payload)

    entry = kitem.custom_properties.sections[0].entries[0]
    assert entry.value == "blue"


@responses.activate
def test_a_value_set_in_the_sdk_must_fit_the_form(dsms, get_mock_kitem_ids):
    dsms.session.ktypes["material"] = KTYPE

    with pytest.raises(ValueError, match="not a valid select option"):
        KItem(**stored_kitem(get_mock_kitem_ids[0], "blue"))


@responses.activate
def test_turning_strict_validation_off_is_deprecated_and_skips_the_checks(
    custom_address,
):
    import warnings

    from dsms.core.dsms import DSMS

    with pytest.warns(DeprecationWarning, match="strict_validation"):
        DSMS(
            host_url=custom_address,
            token="token",
            ping=False,
            auto_fetch_ktypes=False,
            strict_validation=False,
        )

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert validate("color", "blue").value == "blue"


def kitem_with(kitem_id, entries, ktype_id="material"):
    return {
        "id": kitem_id,
        "name": "foo123",
        "ktype_id": ktype_id,
        "custom_properties": {
            "content": {
                "sections": [
                    {"id": "section-1", "name": "Material", "entries": entries}
                ]
            }
        },
    }


@responses.activate
def test_changing_one_value_is_checked_against_the_form(
    dsms, get_mock_kitem_ids
):
    dsms.session.ktypes["material"] = KTYPE
    kitem = KItem(
        **kitem_with(
            get_mock_kitem_ids[0],
            [
                {"id": "color", "label": "Color", "value": "red"},
                {"id": "size", "label": "Size", "value": 3},
            ],
        )
    )

    with pytest.raises(ValueError, match="not a valid select option"):
        kitem.custom_properties.Color = "blue"
    with pytest.raises(ValueError, match="invalid"):
        kitem.custom_properties.Size = "big"

    assert kitem.custom_properties.Color.value.label == "red"
    assert kitem.custom_properties.Size.value == 3

    kitem.custom_properties.Size = 5
    assert kitem.custom_properties.Size.value == 5


@responses.activate
def test_a_loaded_value_that_does_not_fit_can_be_repaired(
    dsms, get_mock_kitem_ids
):
    from dsms.knowledge.utils import _kitem_from_backend

    dsms.session.ktypes["material"] = KTYPE
    payload = kitem_with(
        get_mock_kitem_ids[0],
        [{"id": "color", "label": "Color", "value": "blue"}],
    )
    with pytest.warns(UserWarning, match="kept as stored in DSMS"):
        kitem = _kitem_from_backend(payload)

    kitem.custom_properties.Color = "red"

    assert kitem.custom_properties.Color.value.label == "red"


FUTURE_KTYPE = KType(
    id="future",
    name="Future",
    custom_properties={
        "sections": [
            {
                "id": "section-1",
                "name": "Future",
                "inputs": [
                    {"id": "new", "label": "New", "widget": "Future widget"}
                ],
            }
        ]
    },
)


@responses.activate
def test_a_widget_newer_than_the_sdk_is_accepted_with_a_warning(
    dsms, get_mock_kitem_ids
):
    from dsms.knowledge.utils import _kitem_from_backend

    dsms.session.ktypes["future"] = FUTURE_KTYPE
    payload = kitem_with(
        get_mock_kitem_ids[0],
        [{"id": "new", "label": "New", "type": "Future widget", "value": 42}],
        ktype_id="future",
    )

    with pytest.warns(UserWarning, match="Unknown widget type"):
        loaded = _kitem_from_backend(payload)
    with pytest.warns(UserWarning, match="Unknown widget type"):
        created = KItem(**payload)

    assert loaded.custom_properties.New.value == 42
    assert created.custom_properties.New.type == "Future widget"


def test_known_widgets_and_their_old_names_are_still_recognised():
    from dsms.knowledge.webform import Widget

    assert Entry(label="a", type="Select").type == Widget.SELECT.value
    assert Entry(label="b", type="Datetime").type == Widget.DATETIME.value


@responses.activate
def test_entries_compare_by_their_data(dsms, get_mock_kitem_ids):
    import copy

    dsms.session.ktypes["material"] = KTYPE
    kitem = KItem(
        **kitem_with(
            get_mock_kitem_ids[0],
            [{"id": "size", "label": "Size", "value": 3}],
        )
    )
    entry = kitem.custom_properties.Size

    other = Entry(id="size", label="Size", type="Number", value=3)
    other.kitem_id = entry.kitem_id
    assert entry == other  # although only `entry` knows the form
    copied = copy.deepcopy(entry)
    with pytest.raises(ValueError, match="invalid"):
        copied.value = "big"
