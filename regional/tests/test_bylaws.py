"""Bylaws: which settings are in force, what the text says for them, the draft and proposing it."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regional.bylaws import clauses, drafts, template
from regional.forms.bylaws import BylawsDraftForm
from regional.models import BylawsVersion, Election, Region
from regional.rules import defaults as rule_defaults
from regional.tests.factories import MemberFactory, RegionFactory

TRAVEL = {"title": "Travel support", "text": "Teams may get help to travel."}

pytestmark = pytest.mark.django_db


def _version(region, number, state, items=(), custom_text="", **settings):
    return BylawsVersion.objects.create(
        region=region,
        number=number,
        settings=settings,
        items=list(items),
        custom_text=custom_text,
        text="",
        state=state,
        proposed_by=region.created_by,
        adopted_on=datetime.date(2026, 3, 1) if state == BylawsVersion.State.ADOPTED else None,
    )


def test_defaults_apply_until_a_version_is_adopted():
    region = RegionFactory()
    _version(region, 1, BylawsVersion.State.PROPOSED, chair_term_years=1)

    assert template.in_force(region) == (template.DEFAULTS, None)


def test_latest_adopted_version_is_in_force_over_newer_ones_not_adopted():
    region = RegionFactory()
    _version(region, 1, BylawsVersion.State.ADOPTED, chair_term_years=1)
    adopted = _version(region, 2, BylawsVersion.State.ADOPTED, chair_term_years=2)
    _version(region, 3, BylawsVersion.State.REJECTED, chair_term_years=1)
    _version(region, 4, BylawsVersion.State.PROPOSED, chair_term_years=1)

    settings, version = template.in_force(region)

    assert version == adopted
    assert settings == {**template.DEFAULTS, "chair_term_years": 2}


@pytest.mark.parametrize(
    ("setting", "value", "sentence"),
    [
        ("casting_vote", True, "When a vote is tied, the chair has a casting vote."),
        ("casting_vote", False, "The chair does not have a casting vote."),
        ("amendment_majority", template.SIMPLE, "with a simple majority of the votes cast"),
        ("amendment_majority", template.TWO_THIRDS, "with a two-thirds majority of the votes"),
        ("chair_term_years", 1, "A chair serves a term of 1 year and at most two"),
        ("rep_term_years", 3, "the league representatives every 3 years."),
        ("complaints_contact", "board@example.org", "sent in writing to board@example.org."),
        ("ballot_motion", "open", "Motions are decided by open vote, cast electronically."),
        ("ballot_league_rep", "open", "Elections are held by open vote, cast electronically."),
        ("ballot_motion", "secret", "Motions are decided by secret ballot, cast electronically."),
    ],
)
def test_text_follows_the_setting(setting, value, sentence):
    text = template.render(RegionFactory(), {**template.DEFAULTS, setting: value})

    assert sentence in " ".join(text.split())


def test_region_without_junior_league_keeps_the_article_numbers():
    text = template.render(RegionFactory(leagues=[]), template.DEFAULTS)

    assert "8.1 Not applicable" in text
    assert "Article 12. Adoption" in text


def test_adopted_text_names_the_day_it_was_adopted():
    region = RegionFactory()
    version = _version(region, 1, BylawsVersion.State.ADOPTED)
    version.text = template.render(region, version.settings)

    assert "adopted on 1 March 2026" in template.text_in_force(version)


def test_the_public_history_does_not_show_the_account_of_a_proposer_without_a_profile(client):
    region = RegionFactory(state=Region.State.ACCREDITED)
    _version(region, 1, BylawsVersion.State.PROPOSED)

    page = client.get(reverse("regional:bylaws", kwargs={"slug": region.slug}))

    assert region.created_by.email not in page.content.decode()
    assert "A site admin" in page.content.decode()


def _post(region, user, action="save", items=None, **changed):
    """What the draft's page posts: the form as it shows it, with ``changed`` on top."""
    shown = BylawsDraftForm(region=region, user=user)
    items = shown.items.initial if items is None else items
    data = {name: shown[name].value() for name in shown.fields}
    data = {key: value for key, value in data.items() if value not in (None, False)}
    data.update(changed, action=action)
    data.update({"items-TOTAL_FORMS": len(items), "items-INITIAL_FORMS": 0})
    for index, item in enumerate(items):
        data.update({f"items-{index}-{key}": value for key, value in item.items()})
    return data


def _form(region, user, action="save", **changed):
    return BylawsDraftForm(_post(region, user, action, **changed), region=region, user=user)


def _insider(client):
    region = RegionFactory()
    member = MemberFactory(region=region, founder="yes")
    client.force_login(member.user)
    return region, member.user


def _url(region, name):
    return reverse(f"regional:{name}", kwargs={"slug": region.slug})


def test_a_draft_is_saved_marked_as_sent_and_proposed(client):
    region, user = _insider(client)
    client.post(_url(region, "bylaws_propose"), _post(region, user, chair_term_years=2))
    client.post(
        _url(region, "bylaws_propose"),
        _post(region, user, items=[TRAVEL], reason="Three years is long."),
    )

    draft = region.bylaws.get()
    assert (draft.state, draft.settings["chair_term_years"], draft.items) == ("draft", 2, [TRAVEL])
    assert template.in_force(region) == (template.DEFAULTS, None)

    client.post(
        _url(region, "bylaws_draft_sent"), {"token": drafts.draft_of(region).updated_at.isoformat()}
    )
    draft.refresh_from_db()
    assert draft.feedback_sent_on == timezone.localdate()

    client.post(_url(region, "bylaws_draft_call"), {"token": draft.updated_at.isoformat()})
    draft.refresh_from_db()
    motion = draft.motion
    assert (draft.state, motion.kind) == ("proposed", Election.Kind.MOTION)
    assert "Three years is long." in motion.text
    assert "Term of a chair: 3 years → 2 years" in motion.text
    assert "Article added: Travel support" in motion.text


def test_the_draft_page_proposes_what_it_shows(client):
    region, user = _insider(client)

    client.post(_url(region, "bylaws_propose"), _post(region, user, "propose", rep_term_years=3))

    assert region.bylaws.get().motion.title == "Adopt bylaws version 1"


def test_a_button_on_a_page_older_than_the_draft_changes_nothing(client):
    region, user = _insider(client)
    client.post(_url(region, "bylaws_propose"), _post(region, user, chair_term_years=2))
    draft = region.bylaws.get()

    client.post(_url(region, "bylaws_draft_discard"), {"token": "2020-01-01T00:00:00+00:00"})

    kept = region.bylaws.get()
    assert (kept.state, kept.updated_at) == ("draft", draft.updated_at)


def test_a_discarded_draft_is_gone(client):
    region, user = _insider(client)
    client.post(_url(region, "bylaws_propose"), _post(region, user, chair_term_years=2))

    client.post(
        _url(region, "bylaws_draft_discard"),
        {"token": region.bylaws.get().updated_at.isoformat()},
    )

    assert not region.bylaws.exists()


def test_a_second_start_opens_the_draft_there_is(client):
    region, user = _insider(client)
    client.post(_url(region, "bylaws_propose"), _post(region, user, chair_term_years=2))

    page = client.get(_url(region, "bylaws_propose"))

    assert page.context["form"].instance == region.bylaws.get()


def test_a_save_over_somebody_elses_is_refused(user):
    region = RegionFactory()
    first = _form(region, user, chair_term_years=2)
    assert first.is_valid(), first.errors
    first.save_draft()
    stale = _post(region, user, chair_term_years=1)
    second = _form(region, user, rep_term_years=3)
    assert second.is_valid(), second.errors
    second.save_draft()

    form = BylawsDraftForm(stale, region=region, user=user)

    assert not form.is_valid()
    assert form.has_error("__all__", code="stale")


def test_a_new_draft_copies_the_version_in_force(user):
    region = RegionFactory()
    adopted = _version(
        region,
        1,
        BylawsVersion.State.ADOPTED,
        items=[TRAVEL],
        custom_text="Ours.",
        rep_term_years=3,
    )
    adopted.rules = {"chair": {"nodes": []}}
    adopted.save()

    draft = drafts.new_draft(region, user)

    assert (draft.items, draft.rules, draft.custom_text) == ([TRAVEL], adopted.rules, "Ours.")
    assert draft.settings["rep_term_years"] == 3


def test_putting_the_generated_text_back_drops_the_hand_written_one(user):
    region = RegionFactory()
    _version(region, 1, BylawsVersion.State.ADOPTED, custom_text="Ours.")

    form = _form(region, user, "generated")
    assert form.is_valid(), form.errors

    assert form.save_draft().custom_text == ""


def test_the_one_field_for_elections_sets_league_representatives_and_chairs(user):
    region = RegionFactory()
    form = _form(region, user, ballot_elections="open")
    assert form.is_valid(), form.errors

    draft = form.save_draft()

    settings = draft.settings
    assert (settings["ballot_league_rep"], settings["ballot_chair"]) == ("open", "open")
    assert drafts.changes(draft) == [
        "Elections of people are decided by: Secret ballot → Open vote"
    ]


@pytest.mark.parametrize(
    ("new", "line"),
    [
        ({"ballot_motion": "open"}, "Motions are decided by: Secret ballot → Open vote"),
        ({"items": [TRAVEL, {"title": "Visits", "text": "Yearly."}]}, "Article added: Visits"),
        ({"items": []}, "Article removed: Travel support"),
        ({"items": [{**TRAVEL, "text": "No."}]}, "Article changed: Travel support"),
        (
            {"rules": {"motion_vote": rule_defaults.default_graph("league_rep_vote")}},
            "Election rule changed, who votes on a motion: Everybody who holds a seat on the "
            "board when voting opens. One vote each. → Each team that its institution has "
            "confirmed, when a site admin has confirmed the institution. One vote for each "
            "team, cast by its mentor.",
        ),
        ({"custom_text": "Ours."}, "The whole text changed"),
    ],
)
def test_changes_between_two_versions(new, line):
    region = RegionFactory()
    old = BylawsVersion(settings={}, items=[TRAVEL])
    values = {"settings": {}, "items": [TRAVEL], **new}
    if "ballot_motion" in values:
        values["settings"] = {"ballot_motion": values.pop("ballot_motion")}

    assert template.changes(region, old, BylawsVersion(**values)) == [line]


def test_own_articles_follow_the_generated_ones():
    text = template.render(RegionFactory(), template.DEFAULTS, items=[TRAVEL])

    assert text.index("Article 12. Adoption") < text.index("Article 13. Travel support")
    assert text.endswith("Teams may get help to travel.\n")


def test_a_hand_written_text_is_the_text_in_force():
    version = _version(RegionFactory(), 1, BylawsVersion.State.ADOPTED, custom_text="Ours.")

    assert template.text_in_force(version) == "Ours."


@pytest.mark.parametrize(
    ("open_proposal", "changed", "code"),
    [(True, {"chair_term_years": 2}, "open"), (False, {}, "unchanged")],
)
def test_proposal_is_refused(user, open_proposal, changed, code):
    region = RegionFactory()
    if open_proposal:
        _version(region, 1, BylawsVersion.State.PROPOSED, chair_term_years=1)

    form = _form(region, user, "propose", **changed)

    assert not form.is_valid()
    assert form.has_error("__all__", code=code)


def test_the_public_sees_no_draft(client):
    region = RegionFactory(state=Region.State.ACCREDITED)
    _version(region, 1, BylawsVersion.State.DRAFT, custom_text="Not for the public.")

    page = client.get(_url(region, "bylaws") + "?draft=1")

    assert "Not for the public." not in page.content.decode()
    assert page.context["versions"] == []


def _wording(region, key):
    """How the text generated from the defaults words the required clause ``key``."""
    required = template.required_clauses(region, template.DEFAULTS)
    return next(wording for clause, wording in required if clause.key == key)


def _written(region, user, text):
    form = _form(region, user, custom_text=text)
    assert form.is_valid(), form.errors
    return form.save_draft()


@pytest.mark.parametrize("key", [clause.key for clause in clauses.REQUIRED])
@pytest.mark.parametrize("new", ["{}, unless the Board decides otherwise.", ""])
def test_a_text_that_changes_or_drops_a_required_clause_is_saved_with_that_clause_named(
    user, key, new
):
    region = RegionFactory()
    wording = _wording(region, key)
    generated = template.render(region, template.DEFAULTS)
    text = generated.replace(wording, new.format(wording[:-1]))
    assert text != generated

    draft = _written(region, user, text)

    assert draft.changed_clauses == [key]
    assert region.bylaws.get().custom_text == text.strip()


@pytest.mark.parametrize(
    "rewrite",
    [
        # Lines broken elsewhere and the clauses numbered differently.
        lambda text: text.replace(", ", ",\n    ").replace("\n\n4.2 ", "\n\n§ 4 (2)  "),
        lambda text: text.replace("1.3 Its scope", "1.3 It meets twice a year. Its scope"),
        lambda text: text + "\nArticle 13. Meetings\n\nThe Board meets twice a year.\n",
    ],
)
def test_a_text_that_keeps_every_required_clause_names_none(user, rewrite):
    region = RegionFactory()

    draft = _written(region, user, rewrite(template.render(region, template.DEFAULTS)))

    assert draft.custom_text
    assert draft.changed_clauses == []


def test_a_region_without_a_junior_league_is_not_asked_for_the_junior_clauses():
    region = RegionFactory(leagues=[])
    text = template.render(region, template.DEFAULTS)

    assert template.changed_clauses(region, template.DEFAULTS, text) == []


def test_the_generated_text_in_the_box_again_is_no_hand_written_text(user):
    region = RegionFactory()
    generated = template.render(region, template.DEFAULTS)
    assert _written(region, user, generated.replace(_wording(region, "website"), "")).changed

    draft = _written(region, user, generated.replace("\n", "\r\n"))

    assert (draft.custom_text, draft.changed_clauses) == ("", [])


def test_a_setting_changed_beside_an_untouched_box_keeps_the_text_generated(user):
    region = RegionFactory()

    form = _form(region, user, chair_term_years=1)
    assert form.is_valid(), form.errors

    assert form.save_draft().custom_text == ""


@pytest.mark.parametrize("by_hand", [True, False])
def test_the_motion_shows_the_proposed_text_and_names_the_changed_clauses(client, by_hand):
    region, user = _insider(client)
    changed = {"chair_term_years": 2}
    ours = "Complaints go to the chair, who answers when there is time."
    if by_hand:
        text = template.render(region, template.DEFAULTS)
        changed = {"custom_text": text.replace(_wording(region, "complaints_handling"), ours)}
    client.post(_url(region, "bylaws_propose"), _post(region, user, **changed))
    draft_page = client.get(_url(region, "bylaws")).content.decode()
    client.post(
        _url(region, "bylaws_draft_call"), {"token": region.bylaws.get().updated_at.isoformat()}
    )

    version = region.bylaws.get()
    page = client.get(
        reverse("regional:election", kwargs={"slug": region.slug, "pk": version.motion.pk})
    ).content.decode()

    assert "10.1 The Regional Committee keeps a website in English" in page
    warning = "Article 9.2: the procedure for complaints has a timeline."
    assert (warning in page, warning in draft_page) == (by_hand, by_hand)
    assert (ours in page) == by_hand
    assert page.count("data-changed-clauses") == by_hand
    # Only the changed clause is named.
    assert "Article 9.1:" not in page
