"""Model validators use the form that Pydantic supports in the long run."""

import subprocess
import sys
from pathlib import Path

from pydantic import AnyUrl

from dsms.knowledge.webform import MeasurementUnit, WebformMeasurementUnit

REPOSITORY = Path(__file__).resolve().parents[1]


def test_importing_the_sdk_gives_no_pydantic_deprecation_warning():
    """Validators taking the model as a second argument after ``cls`` are
    deprecated since Pydantic 2.12 and are not accepted by Pydantic 3."""
    code = (
        "import warnings\n"
        "from pydantic.warnings import PydanticDeprecatedSince212\n"
        "warnings.simplefilter('error', PydanticDeprecatedSince212)\n"
        "import dsms\n"
    )
    # A new interpreter, so that the modules are imported (and their
    # validators defined) while the warning is an error.
    subprocess.run([sys.executable, "-c", code], check=True, cwd=REPOSITORY)


def test_measurement_units_keep_their_values():
    iri = "https://w3id.org/emmo#Metre"
    namespace = AnyUrl("https://w3id.org/emmo")

    for model in (MeasurementUnit, WebformMeasurementUnit):
        unit = model(label="Metre", iri=iri, namespace=namespace)

        assert unit.label == "Metre"
        assert str(unit.iri) == iri
        assert str(unit.namespace) == str(namespace)
