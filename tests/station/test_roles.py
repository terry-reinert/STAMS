from typing import Any

import pytest

from stams.catalog.models import Transponder
from stams.drivers.radio import FrequencyRange, Role
from stams.station.roles import (
    DeviceSummary,
    Reason,
    Selection,
    select_devices,
    select_rotator,
)

VHF = [FrequencyRange(low_hz=144_000_000, high_hz=148_000_000)]
UHF = [FrequencyRange(low_hz=430_000_000, high_hz=450_000_000)]
HF = [FrequencyRange(low_hz=1_800_000, high_hz=54_000_000)]


def device_reason(selection: Selection, device: str) -> str:
    return next(r.text for r in selection.reasons if r.device == device)


def role_reasons(selection: Selection) -> dict[Role, str]:
    return {r.role: r.text for r in selection.reasons if r.role is not None}


def make_transponder(
    uplink_hz: int | None = 145_950_000, downlink_hz: int | None = 435_800_000
) -> Transponder:
    return Transponder(
        uuid="t-1",
        norad_id=25544,
        description="Linear",
        kind="transponder",
        uplink_low_hz=uplink_hz,
        uplink_high_hz=uplink_hz,
        downlink_low_hz=downlink_hz,
        downlink_high_hz=downlink_hz,
        uplink_mode="LSB",
        downlink_mode="USB",
        inverting=True,
        baud=None,
        subtone_hz=None,
        callsign=None,
        status="active",
        source="catalog-a",
    )


def radio(
    name: str,
    ranges: list[FrequencyRange],
    *,
    full_duplex: bool = False,
    roles: tuple[Role, ...] = (Role.UPLINK, Role.DOWNLINK),
) -> DeviceSummary:
    return DeviceSummary(
        name=name,
        roles=list(roles),
        coverage={role: ranges for role in roles if role is not Role.ROTATOR},
        full_duplex=full_duplex,
    )


def rotator(name: str) -> DeviceSummary:
    return DeviceSummary(name=name, roles=[Role.ROTATOR], coverage={}, full_duplex=False)


def test_override_wins_over_coverage() -> None:
    devices = [radio("ic9100", VHF + UHF, full_duplex=True), radio("ic7410", HF, full_duplex=True)]
    selection = select_devices(
        devices, {}, make_transponder(), {Role.DOWNLINK: "ic7410", Role.UPLINK: "ic7410"}
    )
    assert selection.uplink == "ic7410"
    assert selection.downlink_primary == "ic7410"
    assert "operator override" in device_reason(selection, "ic7410")


def test_override_naming_unknown_device_raises() -> None:
    with pytest.raises(ValueError, match="nope"):
        select_devices([radio("ic9100", VHF)], {}, make_transponder(), {Role.UPLINK: "nope"})


def test_ten_metre_downlink_picks_hf_radio() -> None:
    devices = [radio("vhf", VHF + UHF), radio("ic7410", HF)]
    preference = {Role.DOWNLINK: ["vhf", "ic7410"]}
    selection = select_devices(devices, preference, make_transponder(145_950_000, 29_400_000), {})
    assert selection.downlink_primary == "ic7410"
    assert "29.400 MHz" in device_reason(selection, "ic7410")


def test_two_metre_downlink_picks_vhf_radio() -> None:
    devices = [radio("ic7410", HF), radio("vhf", VHF + UHF, full_duplex=True)]
    preference = {Role.DOWNLINK: ["vhf", "ic7410"]}
    selection = select_devices(devices, preference, make_transponder(435_800_000, 145_950_000), {})
    assert selection.downlink_primary == "vhf"
    assert "145.950 MHz" in device_reason(selection, "vhf")


def test_other_covering_receivers_become_followers() -> None:
    devices = [
        radio("a", VHF + UHF, full_duplex=True),
        radio("b", UHF),
        radio("c", HF),
        radio("d", UHF),
    ]
    selection = select_devices(devices, {Role.DOWNLINK: ["b"]}, make_transponder(), {})
    assert selection.downlink_primary == "b"
    assert selection.downlink_followers == ["a", "d"]


def test_half_duplex_device_never_holds_both_roles() -> None:
    devices = [radio("half", VHF + UHF), radio("other", UHF)]
    selection = select_devices(devices, {}, make_transponder(), {})
    assert selection.uplink == "half"
    assert selection.downlink_primary == "other"
    assert selection.downlink_followers == []
    assert "half duplex; holds uplink" in device_reason(selection, "half")


def test_half_duplex_with_no_alternative_gives_no_downlink() -> None:
    selection = select_devices([radio("half", VHF + UHF)], {}, make_transponder(), {})
    assert selection.uplink == "half"
    assert selection.downlink_primary is None
    assert Role.DOWNLINK in role_reasons(selection)


def test_full_duplex_device_holds_both_roles() -> None:
    selection = select_devices(
        [radio("ic9100", VHF + UHF, full_duplex=True)], {}, make_transponder(), {}
    )
    assert selection.uplink == selection.downlink_primary == "ic9100"


def test_no_covering_device_gives_none_with_reason() -> None:
    selection = select_devices([radio("hf", HF)], {}, make_transponder(), {})
    assert selection.uplink is None
    assert selection.downlink_primary is None
    assert "145.950 MHz" in role_reasons(selection)[Role.UPLINK]
    assert "435.800 MHz" in role_reasons(selection)[Role.DOWNLINK]


def test_unlisted_devices_follow_preferred_ones() -> None:
    devices = [radio("first", UHF), radio("second", UHF), radio("third", UHF)]
    selection = select_devices(devices, {Role.DOWNLINK: ["third"]}, make_transponder(), {})
    assert selection.downlink_primary == "third"
    assert selection.downlink_followers == ["first", "second"]


def test_coverage_edges_are_inclusive() -> None:
    edge = [FrequencyRange(low_hz=435_800_000, high_hz=436_000_000)]
    selection = select_devices([radio("edge", edge)], {}, make_transponder(), {})
    assert selection.downlink_primary == "edge"


def test_device_named_without_role_is_not_a_candidate() -> None:
    devices = [rotator("g5500"), radio("rx", UHF, roles=(Role.DOWNLINK,))]
    selection = select_devices(devices, {Role.DOWNLINK: ["g5500"]}, make_transponder(), {})
    assert selection.downlink_primary == "rx"
    assert "does not hold role" in device_reason(selection, "g5500")


def test_beacon_without_uplink_has_no_uplink() -> None:
    selection = select_devices(
        [radio("ic9100", VHF + UHF, full_duplex=True)], {}, make_transponder(None), {}
    )
    assert selection.uplink is None
    assert role_reasons(selection)[Role.UPLINK] == "transponder has no uplink"
    assert selection.downlink_primary == "ic9100"


def test_transponder_without_downlink_has_no_downlink() -> None:
    selection = select_devices([radio("ic9100", VHF)], {}, make_transponder(145_950_000, None), {})
    assert selection.downlink_primary is None
    assert role_reasons(selection)[Role.DOWNLINK] == "transponder has no downlink"


def test_rotator_prefers_listed_then_first_holder_then_none() -> None:
    devices = [rotator("a"), rotator("b")]
    assert select_devices(devices, {Role.ROTATOR: ["b"]}, make_transponder(), {}).rotator == "b"
    assert select_devices(devices, {}, make_transponder(), {}).rotator == "a"
    none = select_devices([radio("rx", VHF)], {}, make_transponder(), {})
    assert none.rotator is None
    assert role_reasons(none)[Role.ROTATOR] == "no rotator configured"


def test_preference_order_beats_alphabetical_and_config_order() -> None:
    devices = [radio("a", UHF), radio("b", UHF), radio("c", UHF)]
    selection = select_devices(devices, {Role.DOWNLINK: ["c", "b"]}, make_transponder(), {})
    assert selection.downlink_primary == "c"
    assert selection.downlink_followers == ["b", "a"]


def test_uplink_preference_beats_config_order() -> None:
    devices = [radio("a", VHF, full_duplex=True), radio("b", VHF, full_duplex=True)]
    selection = select_devices(devices, {Role.UPLINK: ["b"]}, make_transponder(), {})
    assert selection.uplink == "b"


def test_downlink_override_is_not_its_own_follower() -> None:
    devices = [radio("a", UHF), radio("b", UHF), radio("c", UHF)]
    selection = select_devices(devices, {}, make_transponder(), {Role.DOWNLINK: "b"})
    assert selection.downlink_primary == "b"
    assert selection.downlink_followers == ["a", "c"]


def test_coverage_upper_edge_is_inclusive() -> None:
    edge = [FrequencyRange(low_hz=435_000_000, high_hz=435_800_000)]
    selection = select_devices([radio("edge", edge)], {}, make_transponder(), {})
    assert selection.downlink_primary == "edge"


def test_override_for_role_the_device_lacks_raises() -> None:
    devices = [rotator("g5500"), radio("rx", UHF)]
    with pytest.raises(ValueError, match=r"uplink names device 'g5500'"):
        select_devices(devices, {}, make_transponder(), {Role.UPLINK: "g5500"})


def test_downlink_override_on_half_duplex_uplink_device_is_refused() -> None:
    selection = select_devices(
        [radio("half", VHF + UHF)], {}, make_transponder(), {Role.DOWNLINK: "half"}
    )
    assert selection.uplink == "half"
    assert selection.downlink_primary is None
    assert device_reason(selection, "half") == (
        "first device covering 145.950 MHz for uplink; half duplex; holds uplink; override refused"
    )
    assert Role.DOWNLINK in role_reasons(selection)


def test_refused_downlink_override_falls_to_next_covering_device() -> None:
    devices = [radio("half", VHF + UHF), radio("rx", UHF), radio("rx2", UHF)]
    overrides = {Role.UPLINK: "half", Role.DOWNLINK: "half"}
    selection = select_devices(devices, {}, make_transponder(), overrides)
    assert selection.uplink == "half"
    assert selection.downlink_primary == "rx"
    assert selection.downlink_followers == ["rx2"]
    assert device_reason(selection, "half") == (
        "operator override; half duplex; holds uplink; override refused"
    )


def test_refused_override_on_device_not_covering_downlink_is_still_explained() -> None:
    devices = [radio("half", VHF), radio("rx", UHF)]
    overrides = {Role.DOWNLINK: "half"}
    selection = select_devices(devices, {}, make_transponder(), overrides)
    assert selection.uplink == "half"
    assert selection.downlink_primary == "rx"
    assert device_reason(selection, "half").endswith("half duplex; holds uplink; override refused")


def test_reasons_use_exact_wording_for_override_and_first_choice() -> None:
    devices = [radio("ic9100", VHF + UHF, full_duplex=True), rotator("g5500")]
    selection = select_devices(devices, {}, make_transponder(), {Role.ROTATOR: "g5500"})
    assert device_reason(selection, "g5500") == "operator override"
    assert device_reason(selection, "ic9100") == (
        "first device covering 145.950 MHz for uplink; "
        "first device covering 435.800 MHz for downlink"
    )


def test_first_rotator_reason_is_exact() -> None:
    selection = select_devices([rotator("g5500")], {}, make_transponder(), {})
    assert device_reason(selection, "g5500") == "first rotator in preference order"


def test_uplink_override_reason_is_exact() -> None:
    selection = select_devices(
        [radio("ic9100", VHF + UHF, full_duplex=True)],
        {},
        make_transponder(),
        {Role.UPLINK: "ic9100"},
    )
    assert device_reason(selection, "ic9100").startswith("operator override; ")


def test_half_duplex_uplink_holder_is_explained_when_it_also_covers_downlink() -> None:
    devices = [radio("ic7410", VHF + UHF), radio("ic9100", VHF + UHF, full_duplex=True)]
    selection = select_devices(devices, {Role.UPLINK: ["ic7410"]}, make_transponder(), {})
    assert selection.uplink == "ic7410"
    assert selection.downlink_primary == "ic9100"
    assert device_reason(selection, "ic7410") == (
        "first device covering 145.950 MHz for uplink; half duplex; holds uplink"
    )


def test_found_downlink_primary_leaves_no_downlink_reason() -> None:
    selection = select_devices(
        [radio("ic9100", VHF + UHF, full_duplex=True)], {}, make_transponder(), {}
    )
    assert selection.downlink_primary == "ic9100"
    assert Role.DOWNLINK not in role_reasons(selection)


def test_frequencies_are_formatted_in_whole_megahertz() -> None:
    selection = select_devices(
        [], {}, make_transponder(uplink_hz=10_368_000_000, downlink_hz=None), {}
    )
    assert role_reasons(selection)[Role.UPLINK] == "no device covers 10368.000 MHz for uplink"


def test_device_without_coverage_for_role_covers_nothing() -> None:
    bare = DeviceSummary(name="bare", roles=[Role.UPLINK], coverage={}, full_duplex=False)
    selection = select_devices([bare], {}, make_transponder(downlink_hz=None), {})
    assert selection.uplink is None


def test_preference_skips_unknown_and_repeated_names() -> None:
    devices = [radio("a", VHF + UHF), radio("b", VHF + UHF)]
    preference = {Role.UPLINK: ["ghost", "b", "b", "a"]}
    selection = select_devices(devices, preference, make_transponder(downlink_hz=None), {})
    assert selection.uplink == "b"


def test_device_named_like_a_role_does_not_collide_with_the_role() -> None:
    selection = select_devices([radio("downlink", VHF + UHF)], {}, make_transponder(), {})
    assert selection.uplink == "downlink"
    assert device_reason(selection, "downlink") == (
        "first device covering 145.950 MHz for uplink; half duplex; holds uplink"
    )
    assert (
        role_reasons(selection)[Role.DOWNLINK]
        == "no available device covers 435.800 MHz for downlink"
    )
    assert {(r.device, r.role) for r in selection.reasons} == {
        ("downlink", None),
        (None, Role.DOWNLINK),
        (None, Role.ROTATOR),
    }


@pytest.mark.parametrize("subject", [{}, {"device": "a", "role": Role.UPLINK}])
def test_reason_names_exactly_one_of_device_and_role(subject: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        Reason(text="x", **subject)


def test_select_rotator_honours_override_then_preference() -> None:
    devices = [radio("rx", VHF), rotator("a"), rotator("b")]
    assert select_rotator(devices, {Role.ROTATOR: ["b"]}, "a") == "a"
    assert select_rotator(devices, {Role.ROTATOR: ["b"]}, None) == "b"
    assert select_rotator(devices, {}, None) == "a"
    assert select_rotator([radio("rx", VHF)], {}, None) is None


def test_select_rotator_rejects_an_override_that_is_not_a_rotator() -> None:
    with pytest.raises(ValueError, match="does not hold that role"):
        select_rotator([radio("rx", VHF), rotator("a")], {}, "rx")
