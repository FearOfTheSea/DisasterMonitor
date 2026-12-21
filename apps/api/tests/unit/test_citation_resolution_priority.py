"""Citation priority changes inspection order, not inclusion or publisher facts."""

import unicodedata

import pytest

from disaster_monitor.domain.collection_retrieval_priority import (
    citation_resolution_priority,
)


def test_specific_disaster_account_precedes_unallocated_death_and_recovery_hints():
    strongest = citation_resolution_priority("Three people killed in overnight flood")
    unallocated = citation_resolution_priority("Football player dies after collision")
    retrospective = citation_resolution_priority("Flood survivors mark anniversary")
    unfamiliar = citation_resolution_priority("Local families describe what happened")
    assert strongest > unallocated > retrospective > unfamiliar


@pytest.mark.parametrize(
    "title",
    [
        "Flood could kill thousands, researchers warn",
        "Flood kills 200 cattle",
        "No deaths reported after earthquake",
        "Flood preparedness exercise simulates three deaths",
        "Flood update: shooting kills five in Riverton",
    ],
)
def test_nonhuman_negated_and_hypothetical_hints_do_not_get_specific_account_rank(
    title,
):
    assert citation_resolution_priority(title) < citation_resolution_priority(
        "Three people killed in overnight flood"
    )


@pytest.mark.parametrize(
    "title, priority",
    [
        ("Lũ quét khiến 3 người thiệt mạng tại Lào Cai", 4),
        ("Động đất khiến 7 người tử vong", 4),
        ("Mưa lũ làm 10 người chết", 4),
        ("Nước sông Trà Khúc tràn bờ ở Quảng Ngãi", 2),
        ("El riu Magre es desborda de nou", 2),
        ("Dự báo đường ngập sâu ở Quảng Ngãi", 0),
        ("Quảng Ngãi chưa ghi nhận tuyến đường nào bị ngập", 0),
        ("No one died in floods", 0),
        ("Not one child died in floods", 0),
        ("Flood kills nobody", 0),
        ("Cảnh báo mưa lũ có thể khiến 10 người chết", 0),
        ("Lũ quét khiến 8 người thiệt mạng, mất tích", 0),
        ("Dự báo lũ quét khiến 3 người thiệt mạng", 0),
        ("Sạt lở đất khiến 5 người mất tích", 0),
        ("Flood drill simulates two people killed", 0),
        ("Flood kills 200 cattle", 0),
    ],
)
def test_only_observed_human_losses_get_fatality_priority(title, priority):
    for form in ("NFC", "NFD"):
        assert (
            citation_resolution_priority(unicodedata.normalize(form, title)) == priority
        )
