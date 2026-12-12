"""Field layouts for version-one Ground imagery request records.

Each layout explicitly names the fields that may be persisted. Changes to the
domain records do not silently expose new fields in the durable document.
"""

from disaster_monitor.application.ground_imagery.models import (
    ImageryArtifactReference,
    ImageryPreparationFailure,
    RegionResolution,
    RegionResolutionState,
    RoleWindow,
    SensorSearchStatus,
)
from disaster_monitor.application.ports.ground_imagery.rendering import ImageryGrid
from disaster_monitor.domain.imagery.observations import (
    AcquisitionIdentity,
    CaptureInterval,
    ImpactOnset,
    Observation,
    ObservationQuality,
    ObservationReadiness,
    QualityState,
    Sensor,
    TemporalRole,
)
from disaster_monitor.domain.imagery.regions import (
    AssociationStatus,
    ImageryRegionVersion,
    RegionEvidence,
    RegionRole,
    RegionSource,
    RegionSourceKind,
    polygon_from_geojson,
)
from disaster_monitor.infrastructure.ground_imagery import (
    repository_codec_values as values,
)

_POLYGON = values.DocumentField(
    lambda document, name: polygon_from_geojson(values.mapping(document, name)),
    lambda value: value.as_geojson(),
)
# Region evidence historically reports malformed time values as timestamp items.
_EVIDENCE_TIMESTAMP = values.DocumentField(
    lambda document, name: values.parse_datetime(document.get(name)),
    values.TIMESTAMP.write,
)
_SENSOR = values.enum_field(Sensor)
_TEMPORAL_ROLE = values.enum_field(TemporalRole)
_ASSOCIATION = values.enum_field(AssociationStatus)
_OPTIONAL_TEXT = values.nullable(values.TEXT)
_OPTIONAL_INTEGER = values.nullable(values.INTEGER)
_OPTIONAL_TIMESTAMP = values.nullable(values.TIMESTAMP)

REGION_SOURCE = values.DocumentLayout(
    RegionSource,
    source_id=values.TEXT,
    source_kind=values.enum_field(RegionSourceKind),
    publisher=values.TEXT,
    reference=values.TEXT,
    source_crs=values.TEXT,
    captured_at=values.nullable(_EVIDENCE_TIMESTAMP),
    represented_year=_OPTIONAL_INTEGER,
    attribution=_OPTIONAL_TEXT,
    metadata=values.TEXT_PAIRS,
)

REGION_EVIDENCE = values.DocumentLayout(
    RegionEvidence,
    evidence_id=values.TEXT,
    geometry=values.nullable(_POLYGON),
    source=REGION_SOURCE.object_field(),
    association=_ASSOCIATION,
    semantic_role=values.TEXT,
    component_id=_OPTIONAL_TEXT,
    place_name=_OPTIONAL_TEXT,
    country_code=_OPTIONAL_TEXT,
    observed_at=values.nullable(_EVIDENCE_TIMESTAMP),
    derivation_inputs=values.TEXT_LIST,
)


def _read_region_evidence(document: object) -> RegionEvidence:
    evidence = values.mapping_value(document)
    values.require_mapping(evidence.get("source"))
    return REGION_EVIDENCE.decode(evidence)


_EVIDENCE_LIST = values.DocumentField(
    lambda document, name: tuple(
        _read_region_evidence(item) for item in values.list_value(document, name)
    ),
    lambda evidence: [REGION_EVIDENCE.encode(item) for item in evidence],
)

REGION = values.DocumentLayout(
    ImageryRegionVersion,
    region_id=values.TEXT,
    version=values.INTEGER,
    core=_POLYGON,
    inspection=_POLYGON,
    source_footprints=_EVIDENCE_LIST,
    core_role=values.enum_field(RegionRole),
    inspection_role=values.enum_field(RegionRole),
    association=_ASSOCIATION,
    parent_region_id=_OPTIONAL_TEXT,
    derivation_inputs=values.TEXT_LIST,
    display_geometry=values.nullable(_POLYGON),
)

REGION_RESOLUTION = values.DocumentLayout(
    RegionResolution,
    state=values.enum_field(RegionResolutionState),
    region=values.nullable(REGION.object_field()),
    alternatives=_EVIDENCE_LIST,
    warnings=values.TEXT_LIST,
    reason_code=_OPTIONAL_TEXT,
)

ONSET = values.DocumentLayout(
    ImpactOnset,
    earliest=values.TIMESTAMP,
    latest=values.TIMESTAMP,
    source_id=values.TEXT,
    precision=values.TEXT,
)

ROLE_WINDOW = values.DocumentLayout(
    RoleWindow,
    role=_TEMPORAL_ROLE,
    sensor=_SENSOR,
    start=values.TIMESTAMP,
    end=values.TIMESTAMP,
    expanded_start=values.TIMESTAMP,
    expanded_end=values.TIMESTAMP,
)

IDENTITY = values.DocumentLayout(
    AcquisitionIdentity,
    product_id=values.TEXT,
    provider=values.TEXT,
    revision=_OPTIONAL_TEXT,
    acquisition_id=_OPTIONAL_TEXT,
    datatake_id=_OPTIONAL_TEXT,
    platform=_OPTIONAL_TEXT,
    processing_version=_OPTIONAL_TEXT,
    source_url=_OPTIONAL_TEXT,
)

CAPTURE = values.DocumentLayout(
    CaptureInterval, start=values.TIMESTAMP, end=values.TIMESTAMP
)

QUALITY = values.DocumentLayout(
    ObservationQuality,
    covered_fraction=values.NUMBER,
    usable_fraction=values.NUMBER,
    obscured_fraction=values.NUMBER,
    uncertain_fraction=values.NUMBER,
    uncovered_fraction=values.NUMBER,
    component_usable_fractions=values.DocumentField(
        lambda document, name: tuple(
            (values.string_first(item, name), values.number_item(item))
            for item in values.list_value(document, name)
        ),
        lambda items: [list(item) for item in items],
    ),
    quality_state=values.enum_field(QualityState),
    mask_definition=values.TEXT,
)

_OPTIONAL_QUALITY = values.nullable(QUALITY.object_field())

OBSERVATION = values.DocumentLayout(
    Observation,
    observation_id=values.TEXT,
    sensor=_SENSOR,
    identity=IDENTITY.object_field(),
    capture=CAPTURE.object_field(),
    footprint=_POLYGON,
    readiness=values.enum_field(ObservationReadiness),
    quality=_OPTIONAL_QUALITY,
    acquisition_group_id=_OPTIONAL_TEXT,
    mode=_OPTIONAL_TEXT,
    relative_orbit=_OPTIONAL_INTEGER,
    orbit_direction=_OPTIONAL_TEXT,
    polarizations=values.TEXT_LIST,
    cloud_cover_fraction=values.nullable(values.NUMBER),
    recipe_version=_OPTIONAL_TEXT,
    provider_published_at=_OPTIONAL_TIMESTAMP,
    catalog_updated_at=_OPTIONAL_TIMESTAMP,
    retrieved_at=_OPTIONAL_TIMESTAMP,
    assets=values.TEXT_PAIRS,
)


def read_observation(document: object) -> Observation:
    value = values.mapping_value(document)
    values.require_mapping(value.get("identity"))
    values.require_mapping(value.get("capture"))
    quality = _OPTIONAL_QUALITY.read(value, "quality")
    return OBSERVATION.decode(value, quality=quality)


GRID = values.DocumentLayout(
    ImageryGrid,
    crs=values.TEXT,
    min_x=values.NUMBER,
    min_y=values.NUMBER,
    max_x=values.NUMBER,
    max_y=values.NUMBER,
    pixel_size_m=values.NUMBER,
    width=values.INTEGER,
    height=values.INTEGER,
    resolution_label=values.TEXT,
)

ARTIFACT = values.DocumentLayout(
    ImageryArtifactReference,
    artifact_id=values.TEXT,
    selection_id=values.TEXT,
    sensor=_SENSOR,
    role=_TEMPORAL_ROLE,
    output_kind=values.TEXT,
    content_type=values.TEXT,
    storage_key=values.TEXT,
    byte_count=values.INTEGER,
    sha256=values.TEXT,
    source_product_ids=values.TEXT_LIST,
    grid=GRID.object_field(),
    created_at=values.TIMESTAMP,
)

SEARCH_STATUS = values.DocumentLayout(
    SensorSearchStatus,
    sensor=_SENSOR,
    scanned_count=values.INTEGER,
    scan_complete=values.FLAG,
    next_cursor=_OPTIONAL_TEXT,
    failure_code=_OPTIONAL_TEXT,
    failure_detail=_OPTIONAL_TEXT,
)

PREPARATION_FAILURE = values.DocumentLayout(
    ImageryPreparationFailure,
    request_version=values.INTEGER,
    selection_id=values.TEXT,
    artifact_id=values.TEXT,
    failed_at=values.TIMESTAMP,
    recovered_at=_OPTIONAL_TIMESTAMP,
    failure_count=values.INTEGER,
)
