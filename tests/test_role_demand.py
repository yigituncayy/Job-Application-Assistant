"""Per-role demand: what each kind of advert actually asks for.

The gap table ranks the whole market at once, which blurs the thing that
decides where to apply. A Network Engineer advert and a Support advert want
different stacks, and a technology that looks like a minor gap overall can be
in nearly every advert of one family.
"""

import pytest

from app.tech_analysis import Analysis, AdvertFit, Demand


def _fit(job_id, family, title, wanted, missing=()):
    return AdvertFit(
        job_id=job_id,
        title=title,
        company="X",
        country="Germany",
        mode="Hybrid",
        family=family,
        level="Senior",
        captured_at="2026-09-01",
        wanted=list(wanted),
        have=[w for w in wanted if w not in missing],
        missing=list(missing),
    )


def _analysis(fits, my_years=None):
    demand = {}
    for fit in fits:
        for name in fit.wanted:
            entry = demand.setdefault(name, Demand(name=name, category="Ops"))
            entry.adverts += 1
            entry.my_years = (my_years or {}).get(name)
    return Analysis(demand=demand, families=None, adverts=len(fits),
                    questions=0, fits=fits)


def test_groups_by_family_and_counts_adverts():
    analysis = _analysis([
        _fit("1", "Network", "Network Engineer", ["Cisco", "Firewalls"]),
        _fit("2", "Network", "Network Specialist", ["Cisco", "VPN"]),
        _fit("3", "Support / Helpdesk", "Service Desk", ["ITSM / ITIL"]),
        _fit("4", "Support / Helpdesk", "IT Support", ["ITSM / ITIL"]),
    ])
    roles = {role.family: role for role in analysis.roles()}
    assert roles["Network"].adverts == 2
    assert roles["Support / Helpdesk"].adverts == 2


def test_share_is_per_advert_not_per_mention():
    """A technology named five times in one advert still counts once.

    Otherwise the percentage would measure how wordy an advert was rather than
    how many employers asked.
    """
    analysis = _analysis([
        _fit("1", "Network", "Network Engineer", ["Cisco", "Cisco", "Cisco"]),
        _fit("2", "Network", "Network Engineer", ["Firewalls"]),
    ])
    role = analysis.roles()[0]
    top = dict((name, (count, share)) for name, count, share in role.top)
    assert top["Cisco"] == (1, 50), "repeated mentions must not inflate the count"
    assert top["Firewalls"] == (1, 50)


def test_ranks_by_how_many_adverts_asked():
    analysis = _analysis([
        _fit("1", "Network", "N", ["Cisco", "VPN"]),
        _fit("2", "Network", "N", ["Cisco"]),
        _fit("3", "Network", "N", ["Cisco"]),
    ])
    role = analysis.roles()[0]
    assert role.top[0][0] == "Cisco"
    assert role.top[0][1] == 3
    assert role.top[0][2] == 100


def test_carries_the_applicants_years_for_each_row():
    analysis = _analysis(
        [
            _fit("1", "Network", "N", ["Cisco", "Kubernetes"]),
            _fit("2", "Network", "N", ["Cisco", "Kubernetes"]),
        ],
        my_years={"Cisco": 3.0},
    )
    role = analysis.roles()[0]
    assert role.have_years["Cisco"] == 3.0
    # None, not absent: the GUI paints this row red as "asked for, nothing
    # recorded", which is the only row that should pull the eye.
    assert role.have_years["Kubernetes"] is None


def test_thin_families_are_dropped():
    """One advert is an anecdote, not a demand signal."""
    analysis = _analysis([
        _fit("1", "Network", "N", ["Cisco"]),
        _fit("2", "Network", "N", ["Cisco"]),
        _fit("3", "Data", "Data Engineer", ["SQL"]),
    ])
    families = [role.family for role in analysis.roles()]
    assert "Network" in families
    assert "Data" not in families
    assert "Data" in [r.family for r in analysis.roles(min_adverts=1)]


def test_roles_are_ordered_by_advert_count():
    analysis = _analysis([
        _fit("1", "Data", "D", ["SQL"]),
        _fit("2", "Data", "D", ["SQL"]),
        _fit("3", "Network", "N", ["Cisco"]),
        _fit("4", "Network", "N", ["Cisco"]),
        _fit("5", "Network", "N", ["Cisco"]),
    ])
    assert [role.family for role in analysis.roles()] == ["Network", "Data"]


def test_summary_reads_as_the_question_is_asked():
    analysis = _analysis([
        _fit("1", "Network", "N", ["Cisco", "Firewalls", "VPN"]),
        _fit("2", "Network", "N", ["Cisco", "Firewalls"]),
    ])
    role = analysis.roles()[0]
    assert role.summary().startswith("Cisco, Firewalls")


def test_titles_are_kept_so_a_family_can_be_recognised():
    analysis = _analysis([
        _fit("1", "Network", "Senior Network Engineer", ["Cisco"]),
        _fit("2", "Network", "Senior Network Engineer", ["Cisco"]),
        _fit("3", "Network", "Network Architect", ["Cisco"]),
    ])
    role = analysis.roles()[0]
    assert role.titles.most_common(1)[0] == ("Senior Network Engineer", 2)


def test_labels_are_english():
    """The GUI is English; the labels it displays come from the dictionary."""
    from app.tech_dictionary import CATEGORIES, JOB_FAMILIES, LANGUAGES, SENIORITY

    turkish = set("şğıçöüİŞĞÇÖÜ")
    for label in (
        [label for _, label in CATEGORIES]
        + [family for family, _ in JOB_FAMILIES]
        + [level for level, _ in SENIORITY]
        + list(LANGUAGES)
    ):
        assert not (turkish & set(label)), f"{label!r} is still Turkish"
