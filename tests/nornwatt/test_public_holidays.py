"""Public holidays by country and region name (core/ev/public_holidays).

Neutral examples: the codes are only the holiday library's, nothing of one
installation.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from nornwatt.core.ev import public_holidays as ph
from nornwatt.core.ev.day_types import parse_people, public_holiday
from nornwatt.core.health import PUBLIC_HOLIDAYS, HealthChecks, HealthSnapshot, catalog


def test_codes_resolve_to_names_and_regions_are_listed_by_name() -> None:
    assert ph.country_name("DE") == "Germany"
    assert ph.region_name("DE", "BY") == "Bavaria"
    # The library's local alias stands for its code; a lower-case country too.
    assert ph.region_code("DE", "Bayern") == "BY" and ph.region_name("DE", "Bayern") == "Bavaria"
    assert ph.country_code("deu") == "DE"
    regions = ph.regions("DE")
    assert regions["BY"] == "Bavaria" and list(regions.values()) == sorted(regions.values(), key=str.casefold)
    countries = ph.countries()
    assert countries["LU"] == "Luxembourg" and list(countries.values()) == sorted(countries.values(), key=str.casefold)


def test_a_country_without_regions_has_none_and_deprecated_ones_are_not_offered() -> None:
    assert ph.regions("LU") == {}
    assert ph.regions("XX") == {} and ph.regions(None) == {}
    # A deprecated code the library still accepts is valid, but not offered.
    assert "BYP" not in ph.regions("DE") and ph.problem("DE", "BYP") is None


def test_one_rule_says_which_country_and_region_are_valid() -> None:
    assert ph.problem(None, None) is None
    assert ph.problem("DE", None) is None and ph.problem("DE", "BY") is None
    assert ph.problem("XX", None) == "'XX' is not a country with public holidays"
    assert ph.problem("DE", "ZH") == "'ZH' is not a region of Germany: only its national holidays apply"
    assert ph.problem(None, "BY") is not None


def test_the_next_holidays_cross_the_year_and_stop_after_a_year() -> None:
    days = ph.next_holidays("DE", "BY", date(2026, 12, 20))
    assert [d for d, _ in days] == [date(2026, 12, 25), date(2026, 12, 26), date(2027, 1, 1),
                                     date(2027, 1, 6), date(2027, 3, 26)]
    assert days[2][1] == "New Year's Day"
    # The region's own holidays (Epiphany) only with the region.
    assert date(2027, 1, 6) not in dict(ph.next_holidays("DE", None, date(2026, 12, 20)))
    # The day itself counts; the limit is inclusive.
    assert ph.next_holidays("DE", None, date(2026, 12, 25), count=1)[0][0] == date(2026, 12, 25)
    assert [d for d, _ in ph.next_holidays("DE", None, date(2026, 12, 27), days=5)] == [date(2027, 1, 1)]
    assert ph.next_holidays("DE", None, date(2026, 12, 27), days=4) == []
    assert ph.next_holidays(None, None, date(2026, 12, 20)) == []
    assert ph.next_holidays("XX", None, date(2026, 12, 20)) == []


def test_an_unknown_country_or_region_still_loads_and_is_reported() -> None:
    from nornwatt.config.yaml import YamlConfigLoader, holiday_problems

    text = (
        "devices: {}\n"
        "household:\n"
        "  people:\n"
        "    - {id: alex, holiday_country: XX}\n"
        "    - {id: robin, holiday_country: DE, holiday_region: ZH}\n"
        "    - {id: kim, holiday_country: de, holiday_region: BY}\n"
    )
    cfg = YamlConfigLoader("config.yaml").load_text(text)
    alex, robin, kim = parse_people(cfg.household["people"])
    new_year, epiphany = date(2027, 1, 1), date(2027, 1, 6)
    assert public_holiday(alex.country, alex.region, new_year) is None           # none
    assert public_holiday(robin.country, robin.region, new_year) == "New Year's Day"
    assert public_holiday(robin.country, robin.region, epiphany) is None         # national only
    assert public_holiday(kim.country, kim.region, epiphany) == "Epiphany"
    assert holiday_problems(text) == [
        "household: people: alex: 'XX' is not a country with public holidays",
        "household: people: robin: 'ZH' is not a region of Germany: only its national holidays apply",
    ]


def test_a_wrong_country_or_region_raises_an_alert() -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    snapshot = HealthSnapshot(now=now, uptime_s=3600, holiday_problems=(
        ("Robin", "'ZH' is not a region of Germany: only its national holidays apply"),))
    (finding,) = [f for f in HealthChecks().run(snapshot) if f.kind == PUBLIC_HOLIDAYS]
    assert "Robin: 'ZH' is not a region of Germany" in finding.message
    assert finding.link == "/settings/people"
    assert PUBLIC_HOLIDAYS in {d.kind for d in catalog(snapshot, HealthChecks().settings)}
    assert not [f for f in HealthChecks().run(HealthSnapshot(now=now, uptime_s=3600))
                if f.kind == PUBLIC_HOLIDAYS]
