"""A KType's form includes the fields it inherits through `spec.extends`.

The backend links the knowledge items of a custom property with the
relation of its entry and falls back to dcterms:hasPart without one, so an
inherited field has to keep the relation mapping of its parent's form.
"""

import pytest
import responses

from dsms.core.session import Session
from dsms.knowledge.ktype import KType
from dsms.knowledge.webform import Entry

HAS_SPECIFIED_INPUT = "http://purl.obolibrary.org/obo/OBI_0000293"

PROCESS_FORM = {
    "sections": [
        {
            "id": "process-section",
            "name": "Process",
            "inputs": [
                {
                    "id": "specimen-field",
                    "label": "Specimen",
                    "widget": "Knowledge item",
                    "relationMapping": {
                        "iri": HAS_SPECIFIED_INPUT,
                        "label": "has specified input",
                        "type": "object_property",
                    },
                }
            ],
        }
    ]
}

TENSILE_TEST_FORM = {
    "sections": [
        {
            "id": "tensile-section",
            "name": "Tensile test",
            "inputs": [
                {"id": "speed-field", "label": "Speed", "widget": "Number"}
            ],
        }
    ]
}

SPECIMEN = {
    "id": "698acdc5-dd97-4217-906e-2c0b44248c17",
    "name": "flat specimen",
    "ktype_id": "specimen",
    "slug": "flat-specimen",
}


@pytest.fixture
def ktypes(monkeypatch):
    process = KType(
        id="process", name="Process", custom_properties=PROCESS_FORM
    )
    tensile_test = KType(
        id="tensile-test",
        name="Tensile test",
        custom_properties=TENSILE_TEST_FORM,
        spec={"ktype_id": "tensile-test", "extends": "process"},
    )
    monkeypatch.setattr(
        Session,
        "ktypes",
        {"process": process, "tensile-test": tensile_test},
    )
    return tensile_test


@pytest.fixture
def dsms(custom_address):
    from dsms.core.dsms import DSMS

    with pytest.warns(UserWarning, match="No authentication details"):
        return DSMS(
            host_url=custom_address, ping=False, auto_fetch_ktypes=False
        )


def test_the_parents_come_from_the_spec_and_are_not_pushed(ktypes):
    assert ktypes.extends == "process"
    assert "extends" not in ktypes.model_dump()


def test_the_form_has_the_inherited_sections_first(ktypes):
    from dsms.knowledge.utils import _inherited_custom_properties

    form = _inherited_custom_properties(ktypes)

    assert [section["id"] for section in form["sections"]] == [
        "process-section",
        "tensile-section",
    ]


def test_a_section_of_the_child_replaces_the_parents(ktypes):
    from dsms.knowledge.utils import _inherited_custom_properties

    ktypes.custom_properties = {
        "sections": [
            {**TENSILE_TEST_FORM["sections"][0], "id": "process-section"}
        ]
    }

    form = _inherited_custom_properties(ktypes)

    assert [section["name"] for section in form["sections"]] == [
        "Tensile test"
    ]


def test_the_ancestors_of_the_parents_are_inherited_too(ktypes, monkeypatch):
    from dsms.knowledge.utils import _inherited_custom_properties

    middle = KType(id="test", name="Test", extends="process")
    Session.ktypes["test"] = middle
    ktypes.extends = ["../test/specs/k-type.spec.yaml"]

    form = _inherited_custom_properties(ktypes)

    assert [section["id"] for section in form["sections"]] == [
        "process-section",
        "tensile-section",
    ]


def test_a_flat_dict_maps_an_inherited_field(ktypes):
    from dsms.knowledge.utils import (
        _inherited_custom_properties,
        _transform_custom_properties_schema,
    )

    result = _transform_custom_properties_schema(
        {"Specimen": [SPECIMEN]}, _inherited_custom_properties(ktypes)
    )

    entry = result["sections"][0]["entries"][0]
    assert entry["id"] == "specimen-field"
    assert entry["relationMapping"]["iri"] == HAS_SPECIFIED_INPUT


@responses.activate
def test_an_inherited_entry_gets_the_relation_of_the_field(dsms, ktypes):
    from dsms.knowledge.kitem import KItem

    entry = Entry(id="specimen-field", label="Specimen", value=[SPECIMEN])

    entry = KItem.validate_custom_property_entry(entry, ktypes)

    assert entry.type == "Knowledge item"
    assert entry.relation_mapping.iri == HAS_SPECIFIED_INPUT


@responses.activate
def test_a_kitem_pushes_the_relation_of_an_inherited_field(
    dsms, ktypes, get_mock_kitem_ids
):
    from dsms.knowledge.kitem import KItem

    kitem = KItem(
        id=get_mock_kitem_ids[0],
        name="tensile test",
        ktype_id="tensile-test",
        custom_properties={"Specimen": [SPECIMEN], "Speed": 2},
    )

    pushed = kitem.model_dump(by_alias=True)["custom_properties"]["content"]
    entries = {
        entry["label"]: entry
        for section in pushed["sections"]
        for entry in section["entries"]
    }
    assert entries["Specimen"]["id"] == "specimen-field"
    assert entries["Specimen"]["relationMapping"]["iri"] == HAS_SPECIFIED_INPUT
    assert entries["Speed"]["id"] == "speed-field"
